#!/usr/bin/env bash
# Hybrid-restore test on AWS: does saving only the top layers of a session's KV, and
# recomputing the bottom ones while the top ones load, restore as fast as saving it all?
#
#   bash jobs/aws/hybrid-restore.sh                                 launch, measure, clean up
#   bash jobs/aws/hybrid-restore.sh cleanup                         terminate leftovers
#   REGIONS=us-east-1 SEARCH_MIN=30 bash jobs/aws/hybrid-restore.sh    narrower search
#   DRY=1 DRY_OUT=peer.sh bash jobs/aws/hybrid-restore.sh           build user-data only
#
# Parameters (env): HYB_TOKENS (22000,59000), HYB_SPLITS (0,4,...,32: bottom layers
# recomputed), HYB_LOAD_GBPS (0,0.9: read-rate caps in GB/s, 0 = uncapped; set these from
# the restore profile's measured rates), HYB_RUNS (5).
#
# Same two-node shape, zone search and safeguards as jobs/aws/restore-profile.sh; plan and
# pass/fail criteria in docs/hybrid-restore-plan.md:
# 1. A memory node (r7i.xlarge, ~$0.27/h) exports 24 GB of RAM over NFS
#    (jobs/aws/peer_node.sh) and carries this run's code (kvevac/hybrid_*.py +
#    hybrid-restore-job.sh) in its export as code.tgz. Its own shutdown timer is
#    PEER_MAX_MIN.
# 2. kvevac-aws.sh launches one on-demand g6e.xlarge (L40S) in the same zone with
#    KVEVAC_JOB=planner, whose hook unpacks that code and sources the job.
# 3. Results come back over the serial console into $KVEVAC_RUNS/latest/results/.
#
# Finding a GPU: L40S capacity is often gone in a zone, and the memory node must share
# the GPU's zone. So the script walks every zone that offers g6e.xlarge in REGIONS
# (us-east-2, then us-east-1), and in each one launches the memory node, asks for the GPU
# once, and terminates the memory node at once if there is none (about a minute of
# r7i time, ~$0.005 per try). It repeats the walk every RETRY_EVERY_S (300) seconds
# for SEARCH_MIN (60) minutes. A region whose G-instance quota is under 4 vCPUs is skipped.
#
# Spending caps: the GPU node powers off (and terminates) after MAX_MIN (55) minutes,
# each memory node after PEER_MAX_MIN = MAX_MIN + 10 (65) minutes, and this script
# terminates every memory node it launched on exit whatever happens. Both caps <= 90.
# Expected: ~40 min GPU + ~45 min memory node, about $1.5; cap about $2.1.
set -euo pipefail
cd "$(dirname "$0")/../.."
export AWS_PAGER=""
REGIONS="${REGIONS:-${AWS_REGION:-us-east-2 us-east-1}}"
export AWS_DEFAULT_REGION="${REGIONS%% *}"
PEER_TYPE="${PEER_TYPE:-r7i.xlarge}"
PEER_RAM_GB="${PEER_RAM_GB:-24}"
MAX_MIN="${MAX_MIN:-55}"
SEARCH_MIN="${SEARCH_MIN:-60}"  # keep walking the zones for an L40S this long
RETRY_EVERY_S="${RETRY_EVERY_S:-300}"
PEER_MAX_MIN="$((MAX_MIN + 10))"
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
  local ids region
  for region in $REGIONS; do
  export AWS_DEFAULT_REGION="$region"
  ids="$(aws ec2 describe-instances --filters "Name=tag:project,Values=$PEER_TAG" \
    Name=instance-state-name,Values=pending,running,stopping,stopped \
    --query 'Reservations[].Instances[].InstanceId' --output text)"
  if [ -n "$ids" ] && [ "$ids" != None ]; then
    say "terminating memory node(s) $ids"
    # shellcheck disable=SC2086
    aws ec2 terminate-instances --instance-ids $ids >/dev/null
  fi
  AWS_REGION="$region" bash jobs/aws/kvevac-aws.sh cleanup  # GPU instances, FIS templates
  done
}

case "${1:-run}" in
  run) ;;
  cleanup) cleanup_all; exit 0 ;;
  *) echo "usage: bash $0 [run|cleanup]"; exit 2 ;;
esac

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

# Memory-node user-data: peer_node.sh with this run's cap and RAM size, and the GPU
# job's code written into the export as /export/code.tgz. Sources go in as plain text and
# the whole file is gzipped (cloud-init unpacks it), which keeps it under EC2's 16 KB
# user-data limit.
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

export KVEVAC_JOB=planner PHASE3_TIER=peer MARKET=on-demand \
  INSTANCE_TYPE=g6e.xlarge ON_DEMAND_PRICE="${ON_DEMAND_PRICE:-1.861}" MAX_MIN \
  VLLM_SPEC="${VLLM_SPEC:-vllm==0.31.0}" PHASE3_CPU_GB="${PHASE3_CPU_GB:-14}" \
  KVEVAC_RUNS="${KVEVAC_RUNS:-$HOME/kvevac-runs/hybrid-restore}"
mkdir -p "$KVEVAC_RUNS"

for region in $REGIONS; do
  leftover="$(aws ec2 describe-instances --region "$region" \
    --filters "Name=tag:project,Values=$PEER_TAG" Name=instance-state-name,Values=pending,running \
    --query 'Reservations[].Instances[].InstanceId' --output text)"
  [ -z "$leftover" ] || [ "$leftover" = None ] \
    || die "memory node(s) from an earlier run still up in $region ($leftover). Run: bash $0 cleanup"
done

peer="" peer_region=""
stop_peer() {  # terminate the current memory node, if any
  if [ -n "$peer" ]; then
    say "terminating memory node $peer"
    aws ec2 terminate-instances --region "$peer_region" --instance-ids "$peer" >/dev/null || true
  fi
  peer="" peer_region=""
}
gpu_pid=""
# On exit (Ctrl-C included) stop the GPU run too: kvevac-aws.sh terminates its instance on
# TERM. A background job ignores Ctrl-C itself, so it has to be told.
trap 'if [ -n "$gpu_pid" ]; then kill "$gpu_pid" 2>/dev/null || true; wait "$gpu_pid" 2>/dev/null || true; fi
      stop_peer; rm -rf "$WORK"' EXIT

# One "region zone subnet" line per zone that offers g6e.xlarge, in REGIONS order;
# regions whose on-demand G quota cannot hold a g6e.xlarge (4 vCPUs) are left out.
zones=""
for region in $REGIONS; do
  quota="$(aws service-quotas get-service-quota --region "$region" --service-code ec2 \
    --quota-code L-DB2E81BA --query Quota.Value --output text 2>/dev/null || echo unknown)"
  if [[ "$quota" =~ ^[0-9.]+$ ]] && [ "${quota%.*}" -lt 4 ]; then
    say "skipping $region: on-demand G quota is $quota vCPUs (a g6e.xlarge needs 4)"
    continue
  fi
  offered=" $(aws ec2 describe-instance-type-offerings --region "$region" \
    --location-type availability-zone --filters Name=instance-type,Values=g6e.xlarge \
    --query 'InstanceTypeOfferings[].Location' --output text | tr '\t' ' ') "
  while read -r az subnet; do
    if [[ "$offered" == *" $az "* ]]; then zones+="$region $az $subnet"$'\n'; fi
  done < <(aws ec2 describe-subnets --region "$region" --filters Name=default-for-az,Values=true \
    --query 'Subnets[].[AvailabilityZone,SubnetId]' --output text | sort)
done
[ -n "$zones" ] || die "no zone in $REGIONS offers g6e.xlarge with a default subnet"
say "zones to try: $(echo "$zones" | awk 'NF {printf "%s ", $2}')"

# try_zone REGION AZ SUBNET: memory node, then one GPU request. 0 = the run happened,
# 1 = no capacity there (everything from the try is already terminated and deleted).
try_zone() {
  local region="$1" az="$2" subnet="$3" ami log tailpid run
  export AWS_DEFAULT_REGION="$region"
  ami="$(aws ssm get-parameter --name \
    /aws/service/canonical/ubuntu/server/22.04/stable/current/amd64/hvm/ebs-gp2/ami-id \
    --query Parameter.Value --output text)"
  if ! peer="$(aws ec2 run-instances --instance-type "$PEER_TYPE" --image-id "$ami" \
      --subnet-id "$subnet" --count 1 --instance-initiated-shutdown-behavior terminate \
      --metadata-options HttpTokens=required,HttpEndpoint=enabled \
      --user-data "fileb://$WORK/peer.sh.gz" \
      --tag-specifications "ResourceType=instance,Tags=[{Key=project,Value=$PEER_TAG},{Key=Name,Value=kvevac-hybrid-restore-peer}]" \
      --query 'Instances[0].InstanceId' --output text 2>"$WORK/peer.err")"; then
    peer=""
    say "no $PEER_TYPE in $az: $(tr '\n' ' ' <"$WORK/peer.err" | cut -c1-120)"
    return 1
  fi
  peer_region="$region"
  export PEER_IP
  PEER_IP="$(aws ec2 describe-instances --instance-ids "$peer" \
    --query 'Reservations[0].Instances[0].PrivateIpAddress' --output text)"
  # No wait for the memory node: the GPU node retries its NFS mount for 10 minutes.
  log="$WORK/attempt.log"
  : >"$log"
  AWS_REGION="$region" SUBNET_ID="$subnet" RETRY_MIN=0 \
    bash jobs/aws/kvevac-aws.sh >"$log" 2>&1 &
  gpu_pid=$!
  # Stay quiet until the GPU request is answered; stream everything once it launched.
  while kill -0 "$gpu_pid" 2>/dev/null && ! grep -q '^\[.*\] launched i-' "$log"; do sleep 2; done
  if grep -q '^\[.*\] launched i-' "$log"; then
    say "memory node $peer ($PEER_TYPE) in $az at $PEER_IP; powers off after $PEER_MAX_MIN min"
    tail -n +1 -f "$log" &
    tailpid=$!
    wait "$gpu_pid" || true
    gpu_pid=""
    sleep 1; kill "$tailpid" 2>/dev/null || true
    return 0
  fi
  wait "$gpu_pid" || true
  gpu_pid=""
  stop_peer
  run="$(readlink "$KVEVAC_RUNS/latest" 2>/dev/null || true)"
  if grep -q -E 'VcpuLimitExceeded|quota too low' "$log"; then
    say "on-demand G quota too low in $region; skipping it"
    zones="$(echo "$zones" | awk -v r="$region" '$1 != r')"
  elif ! grep -q 'no on-demand capacity' "$log"; then
    cat "$log"
    die "the GPU launch in $az failed for a reason other than capacity (log above)"
  else
    say "no L40S in $az"
  fi
  # A try that launched nothing leaves only an empty run directory; drop it.
  if [ -n "$run" ]; then rm -rf "${KVEVAC_RUNS:?}/$run" "$KVEVAC_RUNS/$run.tar.gz"; fi
  return 1
}

give_up=$(($(date +%s) + SEARCH_MIN * 60))
launched=0
while [ "$launched" = 0 ]; do
  while read -r region az subnet; do
    [ -n "$region" ] || continue
    if try_zone "$region" "$az" "$subnet"; then launched=1; break; fi
  done <<<"$zones"
  [ "$launched" = 1 ] && break
  [ -n "$(echo "$zones" | awk NF)" ] || die "no region left with enough G quota"
  [ "$(date +%s)" -lt "$give_up" ] \
    || die "no L40S in any zone for $SEARCH_MIN min; nothing is left running. Try again later."
  say "no L40S anywhere yet; next pass in ${RETRY_EVERY_S}s (searching until $(date -u -r "$give_up" +%H:%M 2>/dev/null || date -u -d "@$give_up" +%H:%M) UTC)"
  sleep "$RETRY_EVERY_S"
done
results="$KVEVAC_RUNS/latest/results"
if [ -f "$results/hybrid.jsonl" ]; then
  python3 -m kvevac.hybrid_bench --summarize "$results/hybrid.jsonl" || true
  say "results in $results (hybrid.jsonl, hybrid-summary.json)"
else
  say "no hybrid.jsonl; see $KVEVAC_RUNS/latest (console.txt, results/job.tail.log)"
fi
