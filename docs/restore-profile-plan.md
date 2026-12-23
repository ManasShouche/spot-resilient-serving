# Restore-path profile: plan (not yet run)

**Question.** On 8 Oct (§2b of `docs/phase3-results.md`), the two-node test evacuated 10.2 GB
of KV to a peer's DRAM over NFS in 6.6 s (~1.5 GB/s). The restore ran at only ~0.9–1.0 GB/s
end to end: 8.31 s restored vs 9.11 s recomputed at 58.8k tokens, and 2.94 s vs 2.39 s at
22k. Is the restore path the bottleneck rather than the network? If so, a small fix could
turn Llama-3.1-8B on an L40S from parity into a clear win.

**Break-even** (arXiv 2610.21500). If you ignore the fixed per-hit cost T0, restore beats
recompute iff B > s·R. Here s = 128 KiB/token (8B, bf16) and R ≈ 6.45k tok/s (58.8k
tokens in 9.11 s), so s·R ≈ 0.85 GB/s. The observed ~0.9 GB/s sits right at that line.
With T0, restore wins only above L\* = T0 / (1/R − s/B). At B = 1.5 GB/s (the write rate),
1/R − s/B ≈ 68 µs/token, so T0 = 0.5 s gives L\* ≈ 7k tokens. At B = 0.9 GB/s,
L\* ≈ 0.5 s / 9 µs ≈ 55k tokens, which matches §2c's "about 54k". `restore_profile.summarize`
fits both TTFT lines and reports the measured crossover, effective B and R.

## 1. The restore path today

The plugin adds nothing to restore (`kvevac/vllm_plugin/manager.py:30-31`). Line refs
below are for vLLM `main` at 34051ad, the commit the plugin targets. The 13 Oct run
recorded vLLM 0.31.0.

1. **Arrival and lookup.** The scheduler asks the connector how many tokens it can
   load (`v1/core/sched/scheduler.py:957-970`). `offloading/scheduler.py:1033-1091`
   then walks the request's chunk keys (`_maximal_prefix_lookup`, 668-700), calling
   `TieringOffloadingManager.lookup` (`tiering/manager.py:383-465`). The manager polls
   finished tier jobs at most once per step (263-273), and the CPU tier misses. The fs
   tier's lookup is async (`tiering/fs/manager.py:216-221`, `tiering/async_lookup.py`):
   keys go to one background thread that checks the chunk files exist over NFS. Until
   that finishes, lookups return RETRY, the connector returns `None`, and the request
   is skipped until a later step.
2. **Promotion (NFS → CPU tier).** On a tier HIT, `_initiate_promotion` (467-515)
   reserves CPU-tier slots and returns HIT_PENDING. At the end of the step,
   `_flush_pending_promotions` (517-541, called from `on_schedule_end` 854-883) submits
   **one load job per (tier, request)**. `FileSystemTierManager.submit_load` (239-276)
   wraps all of that job's paths in **one task**: `enqueue_load(job_id, 1, [load_task])`
   at line 276. So one of the 16 read threads (line 115) reads the whole request's
   prefix: for each ~2 MiB chunk file (16 tokens × 128 KiB), it opens the file (O_DIRECT
   if the probe at 191-201 passed), does one `readv`, and closes it (`fs/io.py:133-163`,
   190-218). A 59k-token prefix is about 3,600 files read back to back. Stores are
   different: the flush submits 256-key jobs (`manager.py:79`), so ~19 jobs spread over
   16 write threads. **That asymmetry alone could explain 1.5 GB/s out and 0.9 GB/s back.**
3. **Host memory.** The read lands directly in the CPU tier: a shared `/dev/shm` region
   that the GPU worker pins (`cpu/gpu_worker.py:201-270`, 816-821). There is no separate
   host memcpy. The job's completion is only seen at the next step's poll
   (`fs/manager.py:279-326` → `_complete_promotion` 275-307), and only then does lookup
   return HIT.
4. **Admission and H2D.** Once every key is a HIT, the scheduler allocates GPU blocks.
   `update_state_after_alloc` calls `manager.prepare_load` (`offloading/scheduler.py:1184`)
   and the request is parked in WAITING_FOR_REMOTE_KVS (`core/sched/scheduler.py:1276-1289`).
   The worker launches the copy (`offloading/worker.py:246-257` → `gpu_worker.py:891-895`
   → `transfer_async` 565-735, a batched swap on a side stream). It reports finished via
   event query (737+). `update_connector_output` (`offloading/scheduler.py:1838-1899`)
   marks it, `_update_waiting_for_remote_kv` (`core/sched/scheduler.py:3070`) returns the
   request to WAITING, and the next step prefills the uncached suffix.

So a restore takes at least ~5 scheduler round trips: lookup (RETRY) → existence check
→ HIT and promotion → step-end submit → single-threaded read → poll → admit and H2D →
finished_recving → suffix prefill. The 8 Oct test drove this through
`gpu_test.py:284-292` (fresh process B on the same tier). The tier was mounted with
`nconnect=8,rsize=1M` (`jobs/aws/instance_job.sh:176-177`) from a tmpfs export with 32
nfsd threads (`jobs/aws/peer_node.sh:14-19`).

## 2. What the profile measures

- **Per-request breakdown** (opt-in; `KVEVAC_RESTORE_PROFILE=<file.jsonl>`; spec module
  `kvevac.vllm_plugin.profiled`, pure logic in `kvevac/vllm_plugin/restore_profile.py`).
  Each line has timestamps and the derived stages:
  - `lookup_s`: first lookup → first tier HIT.
  - `file_read_s`: promotion submitted → read seen done. Also reported: the read pool's
    own `read_io_s`, and `read_GBps`.
  - `host_copy_s`: poll and queue lag, i.e. `file_read_s − read_io_s`. The fs tier has
    no separate host copy.
  - `h2d_s`: load issued → load done (scheduler view). Also `h2d_gpu_s` and `h2d_GBps`
    from CUDA events in the worker, plus whether the CPU tier is pinned.
  - `sched_wait_s`: arrival → first lookup, HIT → submit, and read done → admit.
  - `after_load_s`, `api_s`, and `total_s` (client TTFT). Also the step count.

  With the variable unset, the profiled spec builds exactly the plain manager and
  worker. `manager.py` is unchanged, so the generated `kvevac-aws.sh` stays current.
- **Restore vs recompute** (`kvevac/vllm_plugin/restore_run.py`). One deferred-mode
  vLLM on the GPU node. Each session (turn 2 ≈ 8k, 22k, 40k, 59k tokens) gets its
  turn 1 served and flushed to the NFS tier with the plugin's deadline flush. Then
  there are 5 runs. Within a run the sizes are interleaved, and the mode that goes
  first alternates by run and by size. Before every request the script resets the GPU
  prefix cache and the CPU tier (`/reset_prefix_cache?reset_external=true`, dev mode)
  and drops the page cache.
  - **Restore:** turn 2 as is, so its prefix exists only on the peer.
  - **Recompute:** the same prompt with a fresh `cache_salt`, so no hash matches.
  - **Checks:** each row is checked against its profile record. A restore must have
    read from the tier, and a recompute must have loaded nothing. Invalid rows are
    flagged and excluded. Greedy outputs are compared per run, with top-2 logprobs
    kept to spot ties (§2c).
- **Baselines on the same nodes** (`kvevac/vllm_plugin/restore_bench.py`), before
  vLLM starts:
  - iperf3, 1 and 8 streams, both directions (socket fallback).
  - NFS dd: O_DIRECT write, then reads at 2 MiB and 64 MiB.
  - fio: 1 and 8 jobs.
  - A replay of vLLM's read pattern: 512 files of 2 MiB, read by 1, 4 and 16 threads.
    **The 1-thread vs 16-thread gap directly tests the hypothesis.**
  - torch pinned, pageable and 2 MiB-chunked H2D.

  iperf3 runs again at the end to catch network burst credits running out (both
  instances are "up to" bandwidth types).

## 3. Instances, duration, cost

| | type | price (on-demand) | expected | cap |
|---|---|---|---|---|
| GPU node | g6e.xlarge (L40S, 32 GiB) | $1.861/h (us-east-1; same in us-east-2) | ~35 min, $1.09 | `MAX_MIN=55`: $1.71 |
| memory node | r7i.xlarge (32 GiB; from `two_node.sh`) | **assumed** $0.2646/h | ~45 min, $0.20 | 80 min: $0.35 |
| EBS (150 GB gp3 root), traffic | same-AZ private IPs | | ~$0.02 | ~$0.03 |
| **total** | | | **≈ $1.3** | **≈ $2.1** |

Where the GPU node's time goes:
- Boot and vLLM install: ~8 min. Model download: ~3 min.
- Baselines: ~3 min. Server start: ~4 min. Populating four sessions: ~2 min.
- 40 measured requests: ~5 min (about 51 s per run).
- Network re-check, report, and results over the console: ~5 min.

`restore_run` starts no measurement later than 7 minutes before the cap. Even a failed
first attempt followed by a full rerun stays under $6.

**Runner** (`jobs/aws/restore-profile.sh`, following `two_node.sh` and `planner.sh`):
- It launches the memory node first. The node gets gzipped user-data: `peer_node.sh`
  with its cap, 24 GB of tmpfs, an iperf3 server, and this run's code written into the
  export.
- It then runs `kvevac-aws.sh` with `KVEVAC_JOB=planner`. That hook unpacks the code
  and sources `jobs/aws/restore-profile-job.sh` as `planner_job.sh`.
- Both instances use shutdown behaviour `terminate` and their own shutdown timers. The
  memory-node cap is `MAX_MIN + 10`, and either cap over 90 minutes is refused. The
  script terminates every memory node it launched on exit.
- `bash jobs/aws/restore-profile.sh cleanup` terminates anything tagged `kvevac-peer`
  or `kvevac-aws`.
- Both nodes always share a zone (a cross-AZ tier would change what we measure), but
  the script searches for one: it walks every zone offering g6e.xlarge in `REGIONS`
  (default us-east-2, then us-east-1), launching the memory node, asking once for the
  GPU, and terminating the memory node at once if there is none (~$0.005 a try). It
  repeats the walk every 5 minutes for `SEARCH_MIN` (60) minutes and skips a region
  whose on-demand G quota is under 4 vCPUs. (23 Dec: the first launch only ever asked
  us-east-1c, because the memory node had already pinned the zone.)
- vLLM is pinned to `VLLM_SPEC=vllm==0.31.0` (override if needed).

Results land in `~/kvevac-runs/restore-profile/latest/results/`:
- `restore-profile.json`: rows, breakdowns and summary.
- `restore-profile.jsonl`: raw profile lines.
- `baseline.json`, `baseline-after.json` and `restore-profile.txt`.

## 4. Smallest fix, by dominant stage

| dominant stage / baseline signal | smallest fix |
|---|---|
| `file_read_s`, and the 1-thread replay ≈ restore rate ≪ the 16-thread replay | **Parallel reads.** An out-of-tree fs tier (subclass `FileSystemTierManager`, load it by class name in `secondary_tiers`) whose `submit_load` splits a job into N tasks, `enqueue_load(job_id, N, tasks)`. The pool already counts tasks per job. Keep the partial-failure bookkeeping per sub-task. ~30 lines, no vLLM fork. |
| `file_read_s`, high per-file latency (p50 ≫ 2 MiB / link rate) even with threads | **Bigger reads.** Raise the offload chunk size (more blocks per chunk, so files of 8–32 MiB) to cut open/close RPCs ~4–16×. The cost is coarser partial restores. Also try `nconnect=16`. |
| `file_read_s` ≈ dd/fio single stream ≈ iperf3 | Not the restore path: the link or the peer is the limit. Try a bigger peer (`PEER_TYPE=r7i.2xlarge`) or more streams. Restore is then bounded by the network, as on the write side. |
| `lookup_s` (one thread checking ~3.6k files) | Skip or batch the existence checks. Trust the flush report's key list (the evacuating node knows what it wrote) or parallelize `batch_lookup`. Mostly a T0 fix, which matters for the 8k/22k losses. |
| `host_copy_s` / `sched_wait_s` (step round trips) | Submit promotions as soon as they are queued instead of at step end, and **overlap read with H2D**: promote in 256-key jobs so early chunks are ready while later ones read. Full overlap (admitting a prefix while the rest streams in) needs connector changes and is not small. |
| `h2d_s` or `h2d_GBps` well below the pinned baseline (~20+ GB/s) | **Pinned buffers.** If the worker record says `host_pinned: false`, `cudaHostRegister` of the shm region failed (memlock limit): raise it. If pinned but slow, the per-block copies are too small; bigger chunks help here too. |

If 59k-token restores reach ~1.5 GB/s (the write rate), the model above predicts
TTFT ≈ 5.5 s vs 9.1 s, about 1.6× in favour of restore. The crossover would drop from
~55k to under 10k tokens.

## 5. To launch it (paste into the Mac session)

> In my spot-resilient-serving checkout, pull main (it has `jobs/aws/restore-profile.sh`
> and the restore-profile modules in `kvevac/vllm_plugin/`). First
> run the local checks: `python3 -m pytest -q tests/test_restore_profile*.py` and
> `DRY=1 DRY_OUT=/tmp/peer.sh bash jobs/aws/restore-profile.sh`. Then, with my AWS
> credentials, run `bash jobs/aws/restore-profile.sh` in the foreground (it searches
> us-east-2 and us-east-1 for an on-demand L40S for up to an hour). It
> launches one r7i.xlarge memory node and one on-demand g6e.xlarge, takes about 45
> minutes, and should cost about $1.3 (hard caps: 55 min GPU, 65 min memory node,
> ≈ $2.1). If it stops early or the session drops, run
> `bash jobs/aws/restore-profile.sh cleanup` and confirm nothing tagged `kvevac-peer`
> or `kvevac-aws` is still running. When it finishes, show me the table it prints and
> `~/kvevac-runs/restore-profile/latest/results/restore-profile.json` (summary,
> dominant stage, parity, crossover) and `baseline.json` (1- vs 16-thread NFS file
> reads, iperf3, H2D), and tell me which fix in §4 of `docs/restore-profile-plan.md`
> the data points to.
