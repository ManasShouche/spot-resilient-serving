#!/usr/bin/env bash
# Restore-path profile on AWS: where do the seconds of a KV restore from a peer's DRAM go?
#
#   AWS_REGION=us-east-1 bash jobs/aws/restore-profile.sh          launch, measure, clean up
#   bash jobs/aws/restore-profile.sh cleanup                        terminate leftovers
#   DRY=1 DRY_OUT=peer.sh bash jobs/aws/restore-profile.sh          build user-data only
#
# Same two-node shape as the 8 Oct test (jobs/aws/two_node.sh, docs/phase3-results.md
# §2b), plan in docs/restore-profile-plan.md:
# 1. A memory node (r7i.xlarge, ~$0.27/h) exports 24 GB of RAM over NFS
#    (jobs/aws/peer_node.sh), also runs an iperf3 server, and carries this run's code
#    (the profiled plugin modules + restore-profile-job.sh) in its NFS export, because
#    the GPU node's user-data is full. Its own shutdown timer is PEER_MAX_MIN.
# 2. kvevac-aws.sh launches one on-demand g6e.xlarge (L40S) in the same zone with
#    KVEVAC_JOB=planner, whose hook unpacks that code and sources the job:
#    baselines (NFS dd/fio/file replay, iperf3, pinned H2D), then restore vs recompute
#    at RPROF_TARGETS tokens, RPROF_RUNS runs each, alternating order, with per-stage
#    restore timing (KVEVAC_RESTORE_PROFILE) and greedy-output parity.
# 3. Results come back over the serial console into $KVEVAC_RUNS/latest/results/.
#
# Spending caps: the GPU node powers off (and terminates) after MAX_MIN (55) minutes,
# the memory node after PEER_MAX_MIN = MAX_MIN + RETRY_MIN + 10 (80) minutes, and this
# script terminates the memory node on exit whatever happens. Both caps must be <= 90.
# Expected: ~35 min GPU + ~45 min memory node, about $1.3; cap about $2.1.
set -euo pipefail
cd "$(dirname "$0")/../.."
export AWS_DEFAULT_REGION="${AWS_REGION:-us-east-1}" AWS_PAGER=""
AZ="${AZ:-${AWS_DEFAULT_REGION}c}"
PEER_TYPE="${PEER_TYPE:-r7i.xlarge}"
PEER_RAM_GB="${PEER_RAM_GB:-24}"
MAX_MIN="${MAX_MIN:-55}"
RETRY_MIN="${RETRY_MIN:-15}"  # keep asking for an L40S in $AZ this long
PEER_MAX_MIN="$((MAX_MIN + RETRY_MIN + 10))"
RPROF_TARGETS="${RPROF_TARGETS:-8000,22000,40000,59000}"
RPROF_RUNS="${RPROF_RUNS:-5}"
PEER_TAG=kvevac-peer
say() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*"; }
die() { say "ERROR: $*"; exit 1; }
[ "$MAX_MIN" -le 90 ] && [ "$PEER_MAX_MIN" -le 90 ] \
  || die "caps too long: GPU $MAX_MIN min, memory node $PEER_MAX_MIN min (max 90)"

cleanup_all() {
  local ids
  ids="$(aws ec2 describe-instances --filters "Name=tag:project,Values=$PEER_TAG" \
    Name=instance-state-name,Values=pending,running,stopping,stopped \
    --query 'Reservations[].Instances[].InstanceId' --output text)"
  if [ -n "$ids" ] && [ "$ids" != None ]; then
    say "terminating memory node(s) $ids"
    # shellcheck disable=SC2086
    aws ec2 terminate-instances --instance-ids $ids >/dev/null
  fi
  bash jobs/aws/kvevac-aws.sh cleanup  # GPU instances and FIS templates (project=kvevac-aws)
}

case "${1:-run}" in
  run) ;;
  cleanup) cleanup_all; exit 0 ;;
  *) echo "usage: bash $0 [run|cleanup]"; exit 2 ;;
esac

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# Memory-node user-data: peer_node.sh with this run's cap and RAM size, iperf3 and a
# socket sink for the network baseline, and the GPU job's code written into the export
# as /export/code.tgz. Sources go in as plain text and the whole file is gzipped
# (cloud-init unpacks it), which keeps it under EC2's 16 KB user-data limit.
python3 - "$WORK/peer.sh" "$PEER_MAX_MIN" "$PEER_RAM_GB" "$RPROF_TARGETS" "$RPROF_RUNS" <<'PY'
import gzip, sys
sys.path.insert(0, "jobs/aws")
from build import _strip_docstrings  # same stripping as the GPU node's user-data

out, max_min, ram_gb, targets, runs = sys.argv[1:6]
files = {  # path inside code.tgz -> repository path
    "kvevac/vllm_plugin/restore_profile.py": "kvevac/vllm_plugin/restore_profile.py",
    "kvevac/vllm_plugin/restore_bench.py": "kvevac/vllm_plugin/restore_bench.py",
    "kvevac/vllm_plugin/restore_run.py": "kvevac/vllm_plugin/restore_run.py",
    "kvevac/vllm_plugin/profiled.py": "kvevac/vllm_plugin/profiled.py",
}  # gpu_test.py, core.py and manager.py are already in the GPU node's user-data
code = ["mkdir -p /export/rp-src/kvevac/vllm_plugin"]
for target, source in files.items():
    text = _strip_docstrings(open(source).read())
    assert "RPROF_EOF" not in text
    code += [f"cat > /export/rp-src/{target} <<'RPROF_EOF'", text.rstrip("\n"), "RPROF_EOF"]
job = open("jobs/aws/restore-profile-job.sh").read()
job = "\n".join(ln for ln in job.splitlines() if not ln.lstrip().startswith("#"))
header = f'RPROF_TARGETS="{targets}"\nRPROF_RUNS="{int(runs)}"\n'
code += ["cat > /export/rp-src/planner_job.sh <<'RPROF_EOF'", header + job, "RPROF_EOF",
         "tar -C /export/rp-src -czf /export/code.tgz . && rm -rf /export/rp-src",
         "chmod 644 /export/code.tgz"]
sink = ["# network baseline: iperf3 server, else a python socket sink on 5202",
        "(apt-get install -y -qq iperf3 >/dev/null 2>&1 && iperf3 -s -D) || true",
        "python3 -c \"import socket\ns=socket.create_server(('', 5202))\nwhile True:\n"
        " c,_=s.accept()\n while c.recv(1<<22): pass\n c.close()\" &"]
lines, result = open("jobs/aws/peer_node.sh").read().splitlines(), []
for line in lines:
    if line.startswith('MAX_MIN="${KVEVAC_MAX_MIN'):
        line = f'MAX_MIN="{int(max_min)}"'
    elif line.startswith('RAM_GB="${PEER_RAM_GB'):
        line = f'RAM_GB="{int(ram_gb)}"'
    elif line.startswith("while true; do"):
        result += sink
    result.append(line)
    if line.strip() == "chmod 777 /export":
        result += code
text = "\n".join(result) + "\n"
assert "/export/code.tgz" in text and "iperf3 -s" in text, "peer_node.sh changed"
assert f'MAX_MIN="{int(max_min)}"' in text, "peer_node.sh cap line changed"
open(out, "w").write(text)
packed = gzip.compress(text.encode(), 9, mtime=0)
assert len(packed) < 16384, f"memory-node user-data is {len(packed)} bytes gzipped"
open(out + ".gz", "wb").write(packed)
print(f"memory-node user-data: {len(text)} bytes, {len(packed)} gzipped")
PY

if [ "${DRY:-0}" = 1 ]; then  # stop before launching anything (tests)
  cp "$WORK/peer.sh" "${DRY_OUT:-/dev/stdout}"
  exit 0
fi

leftover="$(aws ec2 describe-instances --filters "Name=tag:project,Values=$PEER_TAG" \
  Name=instance-state-name,Values=pending,running \
  --query 'Reservations[].Instances[].InstanceId' --output text)"
[ -z "$leftover" ] || [ "$leftover" = None ] \
  || die "memory node(s) from an earlier run still up ($leftover). Run: bash $0 cleanup"

subnet="$(aws ec2 describe-subnets --filters Name=default-for-az,Values=true \
  "Name=availability-zone,Values=$AZ" --query 'Subnets[0].SubnetId' --output text)"
[ -n "$subnet" ] && [ "$subnet" != None ] || die "no default subnet in $AZ; set AZ"
ami="$(aws ssm get-parameter --name \
  /aws/service/canonical/ubuntu/server/22.04/stable/current/amd64/hvm/ebs-gp2/ami-id \
  --query Parameter.Value --output text)"
peer="$(aws ec2 run-instances --instance-type "$PEER_TYPE" --image-id "$ami" \
  --subnet-id "$subnet" --count 1 --instance-initiated-shutdown-behavior terminate \
  --metadata-options HttpTokens=required,HttpEndpoint=enabled \
  --user-data "fileb://$WORK/peer.sh.gz" \
  --tag-specifications "ResourceType=instance,Tags=[{Key=project,Value=$PEER_TAG},{Key=Name,Value=kvevac-restore-profile-peer}]" \
  --query 'Instances[0].InstanceId' --output text)"
stop_peer() {
  say "terminating memory node $peer"
  aws ec2 terminate-instances --instance-ids "$peer" >/dev/null || true
  rm -rf "$WORK"
}
trap stop_peer EXIT
peer_ip="$(aws ec2 describe-instances --instance-ids "$peer" \
  --query 'Reservations[0].Instances[0].PrivateIpAddress' --output text)"
say "memory node $peer ($PEER_TYPE) in $AZ at $peer_ip; powers off after $PEER_MAX_MIN min"
aws ec2 wait instance-running --instance-ids "$peer"

# The GPU node: same zone only (a cross-zone tier would change what we measure).
export KVEVAC_JOB=planner PHASE3_TIER=peer PEER_IP="$peer_ip" MARKET=on-demand \
  INSTANCE_TYPE=g6e.xlarge ON_DEMAND_PRICE="${ON_DEMAND_PRICE:-1.861}" MAX_MIN \
  VLLM_SPEC="${VLLM_SPEC:-vllm==0.31.0}" PHASE3_CPU_GB="${PHASE3_CPU_GB:-14}" \
  KVEVAC_RUNS="${KVEVAC_RUNS:-$HOME/kvevac-runs/restore-profile}"
mkdir -p "$KVEVAC_RUNS"
SUBNET_ID="$subnet" RETRY_MIN="$RETRY_MIN" bash jobs/aws/kvevac-aws.sh || true
results="$KVEVAC_RUNS/latest/results"
if [ -f "$results/restore-profile.json" ]; then
  python3 -m kvevac.vllm_plugin.restore_profile "$results/restore-profile.json" || true
  say "results in $results (restore-profile.json, baseline.json, restore-profile.jsonl)"
else
  say "no restore-profile.json; see $KVEVAC_RUNS/latest (console.txt, results/job.tail.log)"
fi
