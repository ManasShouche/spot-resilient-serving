"""jobs/aws/hybrid-restore.sh without AWS: the memory node's user-data (DRY=1) fits EC2's
limit, carries the caps and parameters, and unpacks into a job that runs end to end on
CPU with a tiny random model."""

import gzip
import json
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "jobs/aws/hybrid-restore.sh"


def build(tmp_path: Path, **env: str) -> subprocess.CompletedProcess:
    out = tmp_path / "peer.sh"
    return subprocess.run(["bash", str(SCRIPT)], cwd=ROOT, capture_output=True, text=True,
                          env={**os.environ, "DRY": "1", "DRY_OUT": str(out), **env})


def unpack(tmp_path: Path) -> Path:
    lines = (tmp_path / "peer.sh").read_text().splitlines()
    start = lines.index("mkdir -p /export/hyb-src/kvevac")
    end = next(i for i, ln in enumerate(lines) if ln.startswith("chmod 644 /export/code.tgz"))
    export = tmp_path / "export"
    export.mkdir()
    snippet = "\n".join(lines[start:end + 1]).replace("/export", str(export))
    subprocess.run(["bash", "-c", snippet], check=True)
    src = tmp_path / "src"
    with tarfile.open(export / "code.tgz") as tar:
        tar.extractall(src, filter="data")
    return src


def test_scripts_parse() -> None:
    for name in ("hybrid-restore.sh", "hybrid-restore-job.sh"):
        subprocess.run(["bash", "-n", str(ROOT / "jobs/aws" / name)], check=True)


def test_user_data_fits_and_carries_caps_and_parameters(tmp_path) -> None:
    result = build(tmp_path, MAX_MIN="50", HYB_RUNS="3",
                   HYB_LOAD_GBPS="0,1.5,3", HYB_SPLITS="0,16,32")
    assert result.returncode == 0, result.stderr
    text = (tmp_path / "peer.sh").read_text()
    subprocess.run(["bash", "-n", str(tmp_path / "peer.sh")], check=True)
    assert len(gzip.compress(text.encode(), 9)) < 16384
    assert 'MAX_MIN="60"' in text  # 50 + 10
    assert 'shutdown -h "+$MAX_MIN"' in text
    assert 'HYB_RUNS="3"' in text and 'HYB_LOAD_GBPS="0,1.5,3"' in text
    assert 'HYB_SPLITS="0,16,32"' in text


def test_caps_over_90_minutes_are_refused(tmp_path) -> None:
    result = build(tmp_path, MAX_MIN="85")  # memory node would be 95
    assert result.returncode != 0 and "max 90" in result.stdout


@pytest.mark.parametrize("var,val", [("HYB_LOAD_GBPS", "1;rm -rf /"), ("HYB_SPLITS", "0, 8"),
                                     ("HYB_TOKENS", "22k")])
def test_malformed_parameters_are_refused(tmp_path, var, val) -> None:
    result = build(tmp_path, **{var: val})
    assert result.returncode != 0 and var in result.stderr


def test_searches_every_zone_like_the_restore_profile() -> None:
    text = SCRIPT.read_text()
    assert 'REGIONS="${REGIONS:-${AWS_REGION:-us-east-2 us-east-1}}"' in text
    assert "describe-instance-type-offerings" in text and "try_zone" in text
    assert "SUBNET_ID=" in text and "RETRY_MIN=0" in text  # one GPU ask per zone


def test_unknown_subcommand() -> None:
    result = subprocess.run(["bash", str(SCRIPT), "bogus"], cwd=ROOT, capture_output=True,
                            text=True)
    assert result.returncode == 2 and "cleanup" in result.stdout


def test_payload_runs_end_to_end_on_cpu(tmp_path) -> None:
    pytest.importorskip("torch")
    pytest.importorskip("transformers")
    assert build(tmp_path, HYB_TOKENS="200", HYB_SPLITS="0,3,6", HYB_LOAD_GBPS="0,0.05",
                 HYB_RUNS="2").returncode == 0
    src = unpack(tmp_path)
    (src / "kvevac/__init__.py").touch()  # the GPU node's user-data provides this
    out, tier, root = tmp_path / "out", tmp_path / "tier", tmp_path / "root"
    for d in (out, tier, root):
        d.mkdir()
    driver = f"""
event() {{ echo "EVENT $*"; }}
PYTHON=python3 MODEL=unused OUT={out} TIER_BASE={tier} ROOT={root} MAX_MIN=55
HYB_EXTRA_ARGS="--tiny --device cpu --dtype float32"
export PYTHONPATH={src}
. {src}/planner_job.sh
echo "STATUS $?"
"""
    r = subprocess.run(["bash", "-c", driver], capture_output=True, text=True, timeout=600,
                       cwd=tmp_path)  # so only the unpacked code is importable
    assert "STATUS 0" in r.stdout, r.stdout + r.stderr + (root / "job.log").read_text()
    recs = [json.loads(ln) for ln in (out / "hybrid.jsonl").read_text().splitlines()]
    assert len(recs) == 2 * 2 * 3  # runs x caps x splits
    summary = json.loads((out / "hybrid-summary.json").read_text())
    assert summary["outputs_matched"] == "3/3"
    assert "outputs matched 3/3" in r.stdout
    assert not (tier / "hybrid-store").exists()  # cleaned off the memory node


FAKE_AWS = r'''#!/usr/bin/env python3
"""Just enough of the aws CLI for the zone search: no memory-node capacity anywhere."""
import json, os, sys
args = sys.argv[1:]
log = os.environ["FAKE_LOG"]
region = args[args.index("--region") + 1] if "--region" in args else os.environ.get("AWS_DEFAULT_REGION")
with open(log, "a") as f:
    f.write(json.dumps({"region": region, "args": args[:2]}) + "\n")
op = " ".join(args[:2])
if op == "ec2 describe-instances":
    print("None")
elif op == "service-quotas get-service-quota":
    print("0" if region == os.environ.get("FAKE_LOW_QUOTA") else "8")
elif op == "ec2 describe-instance-type-offerings":
    print(f"{region}a\t{region}b")
elif op == "ec2 describe-subnets":
    print(f"{region}a\tsubnet-{region}a\n{region}b\tsubnet-{region}b\n{region}c\tsubnet-{region}c")
elif op == "ssm get-parameter":
    print("ami-123")
elif op == "ec2 run-instances":
    sys.stderr.write("An error occurred (InsufficientInstanceCapacity)\n")
    sys.exit(254)
else:
    sys.stderr.write(f"fake aws: unexpected {args}\n")
    sys.exit(2)
'''


@pytest.mark.parametrize("low_quota", ["", "us-east-2"])
def test_zone_search_walks_every_offered_zone_then_gives_up(tmp_path, low_quota) -> None:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    aws = bindir / "aws"
    aws.write_text(FAKE_AWS)
    aws.chmod(0o755)
    log = tmp_path / "aws.log"
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "FAKE_LOG": str(log),
           "FAKE_LOW_QUOTA": low_quota, "SEARCH_MIN": "0", "RETRY_EVERY_S": "0",
           "KVEVAC_RUNS": str(tmp_path / "runs")}
    env.pop("AWS_REGION", None)
    r = subprocess.run(["bash", str(SCRIPT)], cwd=ROOT, capture_output=True, text=True,
                       env=env, timeout=120)
    assert r.returncode != 0
    assert "no L40S in any zone" in r.stdout and "nothing is left running" in r.stdout
    tried = [ln for ln in r.stdout.splitlines() if "no r7i.xlarge in" in ln]
    expected = ["us-east-1a", "us-east-1b"] if low_quota else \
        ["us-east-2a", "us-east-2b", "us-east-1a", "us-east-1b"]
    assert [ln.split(" in ")[1].split(":")[0] for ln in tried] == expected  # c isn't offered
    if low_quota:
        assert "skipping us-east-2" in r.stdout
