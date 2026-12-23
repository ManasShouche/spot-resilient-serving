#!/usr/bin/env bash
# Restore-path profile on AWS: where do the seconds of a KV restore from a peer's DRAM go?
#
#   bash jobs/aws/restore-profile.sh                                launch, measure, clean up
#   bash jobs/aws/restore-profile.sh cleanup                        terminate leftovers
#   REGIONS=us-east-1 SEARCH_MIN=30 bash jobs/aws/restore-profile.sh   narrower search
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
# Expected: ~35 min GPU + ~45 min memory node, about $1.3; cap about $2.1.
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
RPROF_TARGETS="${RPROF_TARGETS:-8000,22000,40000,59000}"
RPROF_RUNS="${RPROF_RUNS:-5}"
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

export KVEVAC_JOB=planner PHASE3_TIER=peer MARKET=on-demand \
  INSTANCE_TYPE=g6e.xlarge ON_DEMAND_PRICE="${ON_DEMAND_PRICE:-1.861}" MAX_MIN \
  VLLM_SPEC="${VLLM_SPEC:-vllm==0.31.0}" PHASE3_CPU_GB="${PHASE3_CPU_GB:-14}" \
  KVEVAC_RUNS="${KVEVAC_RUNS:-$HOME/kvevac-runs/restore-profile}"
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
      --tag-specifications "ResourceType=instance,Tags=[{Key=project,Value=$PEER_TAG},{Key=Name,Value=kvevac-restore-profile-peer}]" \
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
if [ -f "$results/restore-profile.json" ]; then
  python3 -m kvevac.vllm_plugin.restore_profile "$results/restore-profile.json" || true
  say "results in $results (restore-profile.json, baseline.json, restore-profile.jsonl)"
else
  say "no restore-profile.json; see $KVEVAC_RUNS/latest (console.txt, results/job.tail.log)"
fi
