# Portability: other clouds, other engines, other operating systems

Everything measured in this project ran on AWS with vLLM on Linux. This note says what
carries over, what was built to make it carry over, and what has not been tested.

## Clouds: the notice is the budget, and it differs a lot

The handler (`kvevac/notice/handler.py`) now takes a notice source instead of an IMDS
URL. All three sources return the same `Interruption` (action, termination time,
provider, whether the deadline is an estimate), so the flush request the vLLM plugin
receives is identical on every cloud.

| Cloud | Signal the source reads | Deadline | Status |
|---|---|---|---|
| AWS EC2 Spot | IMDSv2 `spot/instance-action` (+ rebalance recommendation) | Absolute `time` in the notice, ~120 s ahead | Measured once: 118 s announced, ≥97 s observed (M) |
| GCP Spot VM, default | `computeMetadata/v1/instance/preempted` turns `TRUE` | None given. No delay before soft-off, then a best-effort shutdown of *up to* 30 s | Mock only |
| GCP Spot VM, `--preemption-notice-duration=120s` (Preview) | Same | 120 s before soft-off, then up to 30 s | Mock only |
| Azure Spot VM | Scheduled Events, `EventType: Preempt` for this VM | `NotBefore`; documented minimum 30 s | Mock only |

`kvevac/notice/clouds.py` has the GCP and Azure sources, mocks of both metadata
servers (header checks, `DocumentIncarnation`, `StartRequests` acknowledgement), and
`detect_source()`, which tells the three apart (AWS and Azure share 169.254.169.254;
only EC2 answers the IMDSv2 token PUT). `tests/test_clouds.py` runs the same handler
end to end against each mock.

Run it with `python -m kvevac.notice.handler --provider {aws,gcp,azure,auto} ...`. On
GCP, pass `--gcp-notice-duration-s 120` if the VM was created with the Preview flag;
the metadata server does not report it, so the source cannot know.

What this means for the research claim: on the AgentX trace, evacuation recovers 46–49%
of reclaim-induced recompute at a 120 s notice but only 8–15% at 30 s
(docs/phase1c-results.md). So the method is worth most on AWS and on GCP with the
120 s option, and is marginal on Azure and default GCP. The paper should say that the
benefit is a property of the cloud's notice contract, not of the mechanism.

Caveats:

- The GCP and Azure formats come from the providers' public documentation as of
  December 2026, read through search results because the doc sites were not reachable
  from the build environment. They have not been checked against a real VM.
- GCP's 30 s shutdown period is best-effort, so the GCP deadline is an upper bound and
  is flagged `deadline_estimated`. The plugin's 2 s deadline margin may be too thin
  there.
- Azure's `acknowledge()` lets the eviction proceed early. Never call it before the
  flush has finished.

## Engines: the boundary is the flush-control protocol

The engine-independent part is `kvevac/vllm_plugin/core.py`: session index, planner
call, block order and the file-based control protocol (`FlushRequest` in, `FlushReport`
out). It imports nothing from vLLM. Only `manager.py` touches vLLM's tiering manager.
A second engine needs its own equivalent of `manager.py` that can:

1. tag cached KV pages with an agent session (vLLM: `kv_transfer_params`),
2. keep those pages off slow storage until a notice, while remembering which are dirty,
3. on a `FlushRequest`, write them to the peer tier in the planner's order and stop at
   the deadline, and
4. write a `FlushReport`.

### SGLang (checked against 1.0.1, December 2026): possible, not built

- **Hook exists.** HiCache loads an out-of-tree L3 backend with
  `--hicache-storage-backend dynamic` and `module_path`/`class_name` in
  `--hicache-storage-backend-extra-config`, so no fork is needed, as with vLLM.
- **Session identity is approximate.** `batch_set_v1` gets page keys plus
  `extra_info.prefix_keys` (the page-hash chain from the sequence start), not a
  session ID. A session's turns share a prefix, so chains can stand in for sessions,
  but two sessions with the same system prompt share their first pages.
- **Deferring writes is the hard part.** The cache controller decides when to back up
  host pages to L3 and calls the backend synchronously. A backend cannot say "not
  yet": it would have to copy the pages into its own host buffer (doubling host RAM for
  idle sessions) or patch the controller. vLLM's offload manager let the plugin decide
  per job, which is why it worked without a fork.
- **Pausing differs.** `/pause_generation` with `mode=in_place` stops all decoding.
  vLLM's `mode=wait` keeps in-flight requests running. For a node that is about to die
  this may be fine, but it changes what the measurements mean.

Verdict: an SGLang adapter is about a week of work plus one GPU run to validate,
and the deferral problem may force a design that costs host memory. It is not built
here. LMCache, which plugs into both vLLM and SGLang, is the other route, but it adds a
third system between the planner and the engine.

## Operating systems

The simulator, planner, cost model, notice sources and mocks are pure standard-library
Python (3.12+), and the test suite has no Linux-only calls. The vLLM plugin and the GPU
test (`kvevac/vllm_plugin/gpu_test.py`, which uses `/dev/shm` and `O_DIRECT`) are
Linux-only because vLLM on GPUs is. The AWS harnesses in `jobs/` are bash.

Tests pass on Linux (Python 3.13). They have not been run on macOS or Windows yet: a
GitHub Actions matrix for Linux, macOS and Windows is ready but needs to be added from
an account with workflow permission.
