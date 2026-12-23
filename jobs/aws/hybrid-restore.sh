#!/usr/bin/env bash
# Hybrid-restore test on AWS: does saving only the top layers of a session's KV, and
# recomputing the bottom ones while the top ones load, restore as fast as saving it all?
#
#   AWS_REGION=us-east-1 bash jobs/aws/hybrid-restore.sh            launch, measure, clean up
#   bash jobs/aws/hybrid-restore.sh cleanup                         terminate leftovers
#   DRY=1 DRY_OUT=peer.sh bash jobs/aws/hybrid-restore.sh           build user-data only
#
# Parameters (env): HYB_TOKENS (22000,59000), HYB_SPLITS (0,4,...,32: bottom layers
# recomputed), HYB_LOAD_GBPS (0,0.9: read-rate caps in GB/s, 0 = uncapped; set these from
# the restore profile's measured rates), HYB_RUNS (5).
#
# Same two-node shape and safeguards as jobs/aws/restore-profile.sh; plan and pass/fail
# criteria in docs/hybrid-restore-plan.md:
# 1. A memory node (r7i.xlarge, ~$0.27/h) exports 24 GB of RAM over NFS
#    (jobs/aws/peer_node.sh) and carries this run's code (kvevac/hybrid_*.py +
#    hybrid-restore-job.sh) in its export as code.tgz. Its own shutdown timer is
#    PEER_MAX_MIN.
# 2. kvevac-aws.sh launches one on-demand g6e.xlarge (L40S) in the same zone with
#    KVEVAC_JOB=planner, whose hook unpacks that code and sources the job.
# 3. Results come back over the serial console into $KVEVAC_RUNS/latest/results/.
#
# Spending caps: the GPU node powers off (and terminates) after MAX_MIN (55) minutes,
# the memory node after PEER_MAX_MIN = MAX_MIN + RETRY_MIN + 10 (80) minutes, and this
# script terminates the memory node on exit whatever happens. Both caps must be <= 90.
# Expected: ~40 min GPU + ~50 min memory node, about $1.5; cap about $2.1.
set -euo pipefail
cd "$(dirname "$0")/../.."
export AWS_DEFAULT_REGION="${AWS_REGION:-us-east-1}" AWS_PAGER=""
AZ="${AZ:-${AWS_DEFAULT_REGION}c}"
PEER_TYPE="${PEER_TYPE:-r7i.xlarge}"
PEER_RAM_GB="${PEER_RAM_GB:-24}"
MAX_MIN="${MAX_MIN:-55}"
RETRY_MIN="${RETRY_MIN:-15}"  # keep asking for an L40S in $AZ this long
PEER_MAX_MIN="$((MAX_MIN + RETRY_MIN + 10))"
HYB_TOKENS="${HYB_TOKENS:-22000,59000}"
HYB_SPLITS="${HYB_SPLITS:-0,4,8,12,16,20,24,28,32}"
HYB_LOAD_GBPS="${HYB_LOAD_GBPS:-0,0.9}"
HYB_RUNS="${HYB_RUNS:-5}"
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

# Memory-node user-data: peer_node.sh with this run's cap and RAM size, and the GPU
# job's code written into the export as /export/code.tgz. Sources go in as plain text and the whole file is gzipped
# (cloud-init unpacks it), which keeps it under EC2's 16 KB user-data limit.
python3 - "$WORK/peer.sh" "$PEER_MAX_MIN" "$PEER_RAM_GB" "$HYB_TOKENS" "$HYB_SPLITS" \
  "$HYB_LOAD_GBPS" "$HYB_RUNS" <<'PY'
import gzip, sys
sys.path.insert(0, "jobs/aws")
from build import _strip_docstrings  # same stripping as the GPU node's user-data

import re

out, max_min, ram_gb, tokens, splits, caps, runs = sys.argv[1:8]
for name, val, pat in (("HYB_TOKENS", tokens, r"\d+(,\d+)*"), ("HYB_SPLITS", splits, r"\d+(,\d+)*"),
                       ("HYB_LOAD_GBPS", caps, r"\d+(\.\d+)?(,\d+(\.\d+)?)*")):
    if not re.fullmatch(pat, val):
        sys.exit(f"{name}={val!r}: want comma-separated numbers")
files = {  # path inside code.tgz -> repository path
    "kvevac/hybrid_restore.py": "kvevac/hybrid_restore.py",
    "kvevac/hybrid_bench.py": "kvevac/hybrid_bench.py",
}
code = ["mkdir -p /export/hyb-src/kvevac"]
for target, source in files.items():
    text = _strip_docstrings(open(source).read())
    assert "HYB_EOF" not in text
    code += [f"cat > /export/hyb-src/{target} <<'HYB_EOF'", text.rstrip("\n"), "HYB_EOF"]
job = open("jobs/aws/hybrid-restore-job.sh").read()
job = "\n".join(ln for ln in job.splitlines() if not ln.lstrip().startswith("#"))
header = (f'HYB_TOKENS="{tokens}"\nHYB_SPLITS="{splits}"\nHYB_LOAD_GBPS="{caps}"\n'
          f'HYB_RUNS="{int(runs)}"\n')
code += ["cat > /export/hyb-src/planner_job.sh <<'HYB_EOF'", header + job, "HYB_EOF",
         "tar -C /export/hyb-src -czf /export/code.tgz . && rm -rf /export/hyb-src",
         "chmod 644 /export/code.tgz"]
lines, result = open("jobs/aws/peer_node.sh").read().splitlines(), []
for line in lines:
    if line.startswith('MAX_MIN="${KVEVAC_MAX_MIN'):
        line = f'MAX_MIN="{int(max_min)}"'
    elif line.startswith('RAM_GB="${PEER_RAM_GB'):
        line = f'RAM_GB="{int(ram_gb)}"'
    result.append(line)
    if line.strip() == "chmod 777 /export":
        result += code
text = "\n".join(result) + "\n"
assert "/export/code.tgz" in text, "peer_node.sh changed"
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
  --tag-specifications "ResourceType=instance,Tags=[{Key=project,Value=$PEER_TAG},{Key=Name,Value=kvevac-hybrid-restore-peer}]" \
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
  KVEVAC_RUNS="${KVEVAC_RUNS:-$HOME/kvevac-runs/hybrid-restore}"
mkdir -p "$KVEVAC_RUNS"
SUBNET_ID="$subnet" RETRY_MIN="$RETRY_MIN" bash jobs/aws/kvevac-aws.sh || true
results="$KVEVAC_RUNS/latest/results"
if [ -f "$results/hybrid.jsonl" ]; then
  python3 -m kvevac.hybrid_bench --summarize "$results/hybrid.jsonl" || true
  say "results in $results (hybrid.jsonl, hybrid-summary.json)"
else
  say "no hybrid.jsonl; see $KVEVAC_RUNS/latest (console.txt, results/job.tail.log)"
fi
