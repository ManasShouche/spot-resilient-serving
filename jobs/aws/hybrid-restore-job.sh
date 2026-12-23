# Hybrid-restore test on the GPU node. jobs/aws/hybrid-restore.sh ships this file as
# planner_job.sh inside the memory node's code.tgz, so instance_job.sh's KVEVAC_JOB=planner
# branch sources it after mounting the peer's NFS export at $TIER_BASE (/mnt/peer). The
# same tarball carries kvevac/hybrid_restore.py and kvevac/hybrid_bench.py.
#
# For each prefix length in HYB_TOKENS, kvevac.hybrid_bench writes every layer's KV to
# the peer, then times restores that recompute the bottom k layers (HYB_SPLITS) while
# reading the top layers back over NFS, at each read-rate cap in HYB_LOAD_GBPS
# (0 = uncapped), HYB_RUNS runs each. Output: hybrid.jsonl + hybrid-summary.json.
# Plan and pass/fail criteria: docs/hybrid-restore-plan.md.
# HYB_EXTRA_ARGS is for the CPU dry run in tests/test_hybrid_restore_runner.py only.
# Sourced, not run: it must leave its status in $? and must not exit.
HYB_TOKENS="${HYB_TOKENS:-22000,59000}"
HYB_SPLITS="${HYB_SPLITS:-0,4,8,12,16,20,24,28,32}"
HYB_LOAD_GBPS="${HYB_LOAD_GBPS:-0,0.9}"
HYB_RUNS="${HYB_RUNS:-5}"
# Stop starting measurements 7 minutes before the spending cap, so results get out.
HYB_DEADLINE=$(( $(date +%s) - $(cut -d. -f1 /proc/uptime) + ${MAX_MIN:-55} * 60 - 420 ))
event hybrid "tokens $HYB_TOKENS splits $HYB_SPLITS caps $HYB_LOAD_GBPS GB/s x $HYB_RUNS runs"
"$PYTHON" -m kvevac.hybrid_bench --model "$MODEL" --store "$TIER_BASE/hybrid-store" \
  --tokens $(echo "$HYB_TOKENS" | tr , ' ') --splits $(echo "$HYB_SPLITS" | tr , ' ') \
  --load-gbps $(echo "$HYB_LOAD_GBPS" | tr , ' ') --repeats "$HYB_RUNS" \
  --deadline-unix "$HYB_DEADLINE" --out "$OUT/hybrid.jsonl" ${HYB_EXTRA_ARGS:-} \
  >>"$ROOT/job.log" 2>&1
HYB_STATUS=$?
tail -n 60 "$ROOT/job.log" | cut -c1-300 >"$OUT/job.tail.log"
rm -rf "$TIER_BASE/hybrid-store"
"$PYTHON" -m kvevac.hybrid_bench --summarize "$OUT/hybrid.jsonl" >"$OUT/hybrid-summary.json" 2>&1 || true
event hybrid "$("$PYTHON" -c 'import json,sys
d=json.load(open(sys.argv[1]))
print("outputs matched", d["outputs_matched"], "; " + "; ".join("%dk cap %s: best k=%d %.2fs x%.2f" % (c["tokens"]//1000, c["load_cap_gbps"], c["best_k"], c["best_s"], c["speedup_vs_better_pure"] or 0) for c in d["cells"]))' "$OUT/hybrid-summary.json" 2>/dev/null || echo "no summary")"
[ "$HYB_STATUS" = 0 ]
