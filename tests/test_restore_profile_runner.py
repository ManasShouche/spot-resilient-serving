"""jobs/aws/restore-profile.sh without AWS: the memory node's user-data it builds (DRY=1)
fits EC2's limit, carries the caps, and unpacks into code the GPU node can run."""

import gzip
import os
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "jobs/aws/restore-profile.sh"


def build(tmp_path: Path, **env: str) -> subprocess.CompletedProcess:
    out = tmp_path / "peer.sh"
    return subprocess.run(["bash", str(SCRIPT)], cwd=ROOT, capture_output=True, text=True,
                          env={**os.environ, "DRY": "1", "DRY_OUT": str(out), **env})


def test_scripts_parse() -> None:
    for name in ("restore-profile.sh", "restore-profile-job.sh"):
        subprocess.run(["bash", "-n", str(ROOT / "jobs/aws" / name)], check=True)


def test_user_data_fits_and_carries_the_caps(tmp_path) -> None:
    result = build(tmp_path, MAX_MIN="50", RETRY_MIN="20", RPROF_RUNS="3")
    assert result.returncode == 0, result.stderr
    text = (tmp_path / "peer.sh").read_text()
    subprocess.run(["bash", "-n", str(tmp_path / "peer.sh")], check=True)
    assert len(gzip.compress(text.encode(), 9)) < 16384
    assert 'MAX_MIN="80"' in text  # 50 + 20 + 10
    assert 'shutdown -h "+$MAX_MIN"' in text
    assert 'RAM_GB="24"' in text and "iperf3 -s -D" in text
    assert 'RPROF_RUNS="3"' in text


def test_caps_over_90_minutes_are_refused(tmp_path) -> None:
    result = build(tmp_path, MAX_MIN="80", RETRY_MIN="15")  # memory node would be 105
    assert result.returncode != 0 and "max 90" in result.stdout


def test_code_payload_unpacks_into_runnable_modules(tmp_path) -> None:
    assert build(tmp_path).returncode == 0
    lines = (tmp_path / "peer.sh").read_text().splitlines()
    start = lines.index("mkdir -p /export/rp-src/kvevac/vllm_plugin")
    end = next(i for i, ln in enumerate(lines) if ln.startswith("chmod 644 /export/code.tgz"))
    export = tmp_path / "export"
    export.mkdir()
    snippet = "\n".join(lines[start:end + 1]).replace("/export", str(export))
    subprocess.run(["bash", "-c", snippet], check=True)
    with tarfile.open(export / "code.tgz") as tar:
        names = {n.removeprefix("./") for n in tar.getnames()}
        tar.extractall(tmp_path / "src", filter="data")
    assert {"planner_job.sh", "kvevac/vllm_plugin/restore_run.py",
            "kvevac/vllm_plugin/profiled.py", "kvevac/vllm_plugin/restore_bench.py",
            "kvevac/vllm_plugin/restore_profile.py"} <= names
    job = (tmp_path / "src/planner_job.sh").read_text()
    assert job.startswith('RPROF_TARGETS="8000,22000,40000,59000"')
    subprocess.run(["bash", "-n", str(tmp_path / "src/planner_job.sh")], check=True)
    for name in names:
        if name.endswith(".py"):
            compile((tmp_path / "src" / name).read_text(), name, "exec")


@pytest.mark.parametrize("cmd", ["bogus"])
def test_unknown_subcommand(cmd: str, tmp_path) -> None:
    result = subprocess.run(["bash", str(SCRIPT), cmd], cwd=ROOT, capture_output=True,
                            text=True)
    assert result.returncode == 2 and "cleanup" in result.stdout
