# Restore-path profile on the GPU node. jobs/aws/restore-profile.sh ships this file as
# planner_job.sh inside the memory node's code.tgz, so instance_job.sh's KVEVAC_JOB=planner
# branch sources it after mounting the peer's NFS export at $TIER_BASE (/mnt/peer). The
# same tarball carries the profiled plugin modules, which it unpacks over $ROOT/src.
#
# 1. baseline.json: NFS read/write (dd, fio, a replay of vLLM's one-file-per-chunk reads
#    with 1/4/16 threads), network (iperf3 to the peer), pinned/pageable H2D (torch).
# 2. restore-profile.json + .jsonl: restore vs recompute at RPROF_TARGETS tokens,
#    RPROF_RUNS runs each, alternating order, with the per-stage restore breakdown.
# 3. baseline-after.json: the network again, to see whether burst credits ran out.
# Sourced, not run: it must leave its status in $? and must not exit.
RPROF_TARGETS="${RPROF_TARGETS:-8000,22000,40000,59000}"
RPROF_RUNS="${RPROF_RUNS:-5}"
# Stop starting measurements 7 minutes before the spending cap, so results get out.
RPROF_DEADLINE=$(( $(date +%s) - $(cut -d. -f1 /proc/uptime) + ${MAX_MIN:-55} * 60 - 420 ))
export DEBIAN_FRONTEND=noninteractive
apt-get -o DPkg::Lock::Timeout=120 install -y -qq fio iperf3 >/dev/null 2>&1 \
  || event rprof "fio/iperf3 not installed; python fallbacks"
event rprof "baseline: network, nfs, h2d"
"$PYTHON" -m kvevac.vllm_plugin.restore_bench --tier-dir "$TIER_BASE/rp-bench" \
  --peer "$PEER_IP" --out "$OUT/baseline.json" >>"$ROOT/job.log" 2>&1 \
  || event error "baseline failed; continuing"
TIER_BPS="$("$PYTHON" -c 'import json,sys; d=json.load(open(sys.argv[1])); print(int((d.get("dd",{}).get("write_GBps") or 1.3)*1e9))' "$OUT/baseline.json" 2>/dev/null || echo 1300000000)"
event rprof "restore vs recompute at $RPROF_TARGETS tokens x $RPROF_RUNS runs; tier $TIER_BPS B/s"
"$PYTHON" -m kvevac.vllm_plugin.restore_run --model "$MODEL" --tier "$TIER_BASE/kvevac-tier" \
  --out "$OUT" --logs "$ROOT" --python "$PYTHON" --cpu-gb "${PHASE3_CPU_GB:-14}" \
  --targets "$RPROF_TARGETS" --runs "$RPROF_RUNS" --tier-bps "$TIER_BPS" \
  --deadline-unix "$RPROF_DEADLINE"
RPROF_STATUS=$?
"$PYTHON" -m kvevac.vllm_plugin.restore_bench --peer "$PEER_IP" --network-only \
  --out "$OUT/baseline-after.json" >>"$ROOT/job.log" 2>&1 || true
"$PYTHON" -m kvevac.vllm_plugin.restore_profile "$OUT/restore-profile.json" \
  >"$OUT/restore-profile.txt" 2>&1 || true
event rprof "$(grep -m1 dominant_stage "$OUT/restore-profile.txt" | tr -d '"')"
[ "$RPROF_STATUS" = 0 ]
