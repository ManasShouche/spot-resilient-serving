# Partial-layer evacuation with a hybrid restore: plan (GPU test not yet run)

**Question.** Restore and recompute tie for Llama-3.1-8B on an L40S (8.3 s vs 9.1 s at
59k tokens, 2.9 s vs 2.4 s at 22k; `docs/phase3-results.md` §2b). Restore systems such as
CacheFlow load part of a prefix's KV while recomputing the rest, so neither half waits for
the other. If restore works that way, the bottom layers' KV is never read back, so **a spot
notice only has to evacuate the top layers**. Does saving only that part keep restore as
fast as saving everything, and so let one notice protect about twice as many sessions?

## Prior art checked (23 Dec 2026)

| Work | What it does | What it leaves open |
|---|---|---|
| CacheFlow, arXiv 2604.25080 (v2 Sep 2026) | Staircase split of the token × layer space between load and recompute, batch-aware DP planner; 2.2–3.0x lower restore latency vs vLLM, LMCache, Cake | Assumes the whole cache is stored. No preemption, failure, deadline or evacuation; unavailable entries just get infinite cost |
| Cake (cited by CacheFlow) | Token split: recompute early tokens, load later ones | Same assumption |
| KVPR, arXiv 2411.17089 (ACL 2025) | Recompute part of the KV from activations on the GPU while the rest crosses PCIe | Offloading for memory, not loss |
| HCache, arXiv 2410.05004 (EuroSys 2025) | Restore from stored hidden states, scheduler balances compute and I/O | Hidden states are smaller than KV only for full multi-head attention. For GQA models like Llama-3.1-8B (8 KV heads), per-layer KV is 2×8×128 = 2,048 values per token vs 4,096 for the hidden state, so storing KV is the cheaper unit |
| CacheBlend, arXiv 2405.16444; DroidSpeak, arXiv 2411.02820 | Per-layer pipelining of selective recompute with loading | Reuse across contexts or models, not loss |
| SpotServe, arXiv 2311.15566 (ASPLOS 2024) | Migrates committed tokens' KV within a ~30 s grace period | Whole KV per token; no layer split; in-flight requests, not idle sessions |
| MorphCloud-LLM, Electronics 2026 (doi 10.3390/electronics15173865) | Streams KV deltas to storage ahead of preemption | Whole KV, write-ahead |

No paper found combines a deadline-bounded save with the knowledge that restore will be
hybrid. Each half has prior art, so the claim is narrow: **when restore is hybrid, evacuate
only what the restore will load.**

## Cost model (`kvevac/hybrid_restore.py`)

With per-layer costs linear in the layers handled, recomputing the bottom `k` of `n` layers
takes `max(R·k/n, L·(n−k)/n)`. At our measured rates (n = 32):

| Turn | L (load) | R (recompute) | Best k | Predicted | Saved share | Lean save (≤15% slower) |
|---|---|---|---|---|---|---|
| 59k | 8.3 s | 9.1 s | 15 | 4.4 s (1.9x) | 53% | 47%, 4.8 s |
| 22k | 2.9 s | 2.4 s | 18 | 1.3 s (1.8x) | 44% | 38%, 1.5 s |

When one side dominates, the gain shrinks: with load 3.25x faster than recompute (as in the
24B 4-bit run on an L4), the best split is only ~1.3x faster and needs ~75% saved. The model
ignores interference between the halves (NFS reads and PCIe copies while the GPU computes)
and attention's rising per-token cost. The GPU run measures both.

## What is built

- `kvevac/hybrid_restore.py`: cost model; `save_top_layers`, `recompute_bottom` (runs the
  prefix through only the bottom `k` layers of a Hugging Face Llama model) and
  `assemble_cache`; `overlapped_restore` puts the H2D copy on a side CUDA stream.
- `tests/test_hybrid_restore.py`: on a random 6-layer GQA Llama in fp32 on CPU, restoring
  from the top `n−k` saved layers plus recomputed bottom layers gives the same greedy tokens
  and logits (atol 1e-5) as a full recompute, for k = 0, 1, 3, 5, 6.
- `kvevac/hybrid_bench.py`: GPU benchmark. Writes each layer's KV to a store directory
  (the memory node's NFS mount), drops the client page cache, then for each `k` times the
  restore: 16 reader threads plus side-stream copies for layers `k..n−1`, overlapped with the
  bottom-layer recompute, plus a 1-token continuation. It records whether greedy output
  matches a full recompute. Smoke-tested on CPU with `--tiny --device cpu`.

## GPU test (after the restore profile)

Launcher: `jobs/aws/hybrid-restore.sh` (job: `jobs/aws/hybrid-restore-job.sh`). It uses the
same two-node shape, zone search and safeguards as `restore-profile.sh`: it walks every
zone offering g6e.xlarge in us-east-2 then us-east-1 (memory node first, one GPU ask, memory
node terminated at once if there is no GPU), every 5 minutes for up to an hour. The GPU node
powers off and terminates after `MAX_MIN` (55) minutes, each memory node after
`MAX_MIN + 10` (65), both capped at 90; memory nodes are terminated on exit, and there is a
`cleanup` subcommand. Parameters: `HYB_TOKENS` (22000,59000), `HYB_SPLITS` (0,4,…,32), `HYB_LOAD_GBPS`
(0,0.9: read-rate caps, 0 = uncapped; set them from the profile's measured rates) and
`HYB_RUNS` (5). Malformed values are refused before anything launches.

    HYB_LOAD_GBPS=0,0.9 bash jobs/aws/hybrid-restore.sh

`tests/test_hybrid_restore_runner.py` builds the memory node's user-data, unpacks the code
it ships and runs the GPU job end to end on CPU with a tiny random model. That dry run
caught a crash that would have killed the first GPU run: the instance strips docstrings,
and the bench built its `--help` text from its docstring.

Same two-node setup as §2b (g6e L40S + r7i memory node over NFS, 8B bf16), 22k and 59k
tokens, k ∈ {0, 4, …, 28, 32}, 5 repeats. About 40 minutes, roughly $2–4.

- **Pass:** at a save share of about 0.5, restore is within 15% of the best split and at
  least 1.3x faster than the better pure strategy, with output matching.
- **Fail:** no split beats the better pure strategy by 10%, or interference removes the
  overlap. That would be reported as a negative result.

The restore-path profile (`docs/restore-profile-plan.md`, about $1.30) runs first. If fixing
single-threaded reads makes pure load much faster than recompute, the predicted hybrid gain
drops toward 1.3x, and this test should run with the fixed read path. (The bench's own reads
are already 16-threaded, so its k = 0 point also shows what a faster read path does.)

Caveats: the bench bypasses vLLM's scheduler, so its pure-load time will be lower than the
plugin's 8.3 s; compare splits against the bench's own k = 0 and k = n points, not against
§2b. Prompts are random token ids, which has no effect on prefill timing.
