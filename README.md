# spot-resilient-serving

**Using the spot-termination notice to save agent sessions' KV caches before a GPU node
disappears.**

Coding agents and other multi-turn LLM workloads keep tens of thousands of tokens of KV
cache per session alive *between* turns. When a spot GPU node is reclaimed, that cache is
lost silently. No request fails, but the next turn of every session on that node pays a
full re-prefill. Existing fault-tolerance work protects in-flight requests, and agent KV
systems protect idle sessions against eviction on a healthy node. The closest work is
concurrent and still unmerged: a Mooncake RFC (#5681, November 2026) moves a departing
*store* node's hottest objects to peers during its shutdown grace period, spot reclaim
included, and an SGLang proposal (#57723) drains idle-session KV to surviving workers.
This project studies the serving node's idle agent sessions, measures the mechanism on
real GPUs, and asks when it pays off.

EC2 gives about two minutes' notice before a reclaim. This project treats that notice as
a budget. A planner decides which session caches to move, and where, given the
deadline, link bandwidth and failure domains. An out-of-tree vLLM plugin carries out the
plan on real GPUs.

What I built:

- **A cost model and planner** (`kvevac/costmodel.py`, `kvevac/planner.py`): when
  restoring a session's KV beats recomputing it, and a deadline-bounded knapsack that
  picks which sessions to evacuate.
- **A discrete-event fleet simulator** (`kvevac/sim.py`) driven by a real trace of 393
  Claude Code sessions (SemiAnalysis AgentX), with paired 95% CIs over seeds.
- **A vLLM plugin** (`kvevac/vllm_plugin/`) that hooks vLLM's tiered KV offload. Session
  KV stays off slow storage until a notice arrives, then the plugin flushes blocks in
  the planner's order and stops at the deadline.
- **AWS harnesses** (`jobs/aws/`) for calibration, a real spot-interruption measurement,
  single-node and two-node evacuation tests, and a planner sweep. Each instance shuts
  itself down on a timer.
- **Notice sources for AWS, GCP and Azure** (`kvevac/notice/`), behind one interface,
  with mocks of each metadata server and auto-detection. Only AWS has run on real
  hardware ([portability.md](docs/portability.md)).

## Results

Each result is tagged **(M)** measured on hardware, **(C)** simulated with constants
calibrated on hardware, or **(S)** simulated.

| Question | Answer |
|---|---|
| How much of a node's KV is idle sessions? | 75–78% on a large node, replaying the real trace (S) |
| Is the notice long enough? | One real EC2 spot interruption gave 118 s of notice; the instance kept running at least 97 s after it (M) |
| Can the plugin move it in time? | 10.2 GB of session KV from an L40S node to a peer's DRAM over NFS in 6.6 s (M) |
| Is restored KV correct? | Greedy output identical to cold recompute, apart from one exact floating-point logit tie (M) |
| How much reclaim cost does it recover? | 47–52% of reclaim-induced recompute at a 2-minute notice, within 5–10 points of continuous replication, with zero steady-state cost (C) |
| At equal memory? | Evacuation still recovers about half; write-through replication does worse than nothing (S) |

![Write-through vs hybrid vs evacuation under a replication bandwidth budget](docs/figures/backpressure.svg)

Where the idea is weaker:

- **Restore vs recompute is a crossover, not a clear win.** For Llama-3.1-8B on an L40S
  they were at parity (TTFT 8.3 s vs 9.1 s at 59k tokens, 2.9 s vs 2.4 s at 22k; single
  runs) (M). A 24B 4-bit model on an L4 restored 2.8–3.7× faster than recompute (M), but
  model, GPU and quantization all changed at once, so that gain cannot be credited to
  model size alone.
- **The planner's ordering barely matters on hardware.** It did no better than
  most-recent, largest-first or random orders (all within 95% CIs, 10 snapshots) (M).
  An offline model over 148 snapshots favours it over recent and random and ties it
  with largest-first (C), but those intervals are probably too narrow.
- **Predicting which sessions will return is the open problem.** A learned predictor
  reaches AUC 0.79 (recency: 0.59) yet closes only about a fifth of the gap to an
  oracle, and not significantly (C).

The notice length depends on the cloud: about 120 s on AWS, a 30 s minimum on Azure,
and on GCP either a best-effort 30 s or 150 s with a Preview option. At 30 s,
evacuation recovers only 8–15% (S), so the method is mainly worth it on AWS and on GCP
with the longer notice.

Limitations: spot GPU capacity was never available, so the notice was measured on a CPU
spot instance (notice timing is an EC2 property, not a GPU one). The "peer" was a CPU
memory node serving RAM over NFS, not a surviving GPU server. Most hardware results are
single runs.

Paper draft: [PDF](docs/paper/main.pdf) · [LaTeX](docs/paper/main.tex) · [Markdown](docs/paper/draft.md)

**Interactive results explorer:** [manasshouche.github.io/spot-resilient-serving/viz](https://manasshouche.github.io/spot-resilient-serving/viz/)
([source](docs/viz/)). It replays the measured notice and flushes to scale, lets you step
through every planner-sweep flush, moves the restore-vs-recompute crossover with the
read-back rate, and plots fleet policies against their network cost. It is a static page
built from `results/` by `scripts/build_viz.py`; it also works opened straight from disk.

## Documents

| Doc | Contents |
|---|---|
| [step0-recon.md](docs/step0-recon.md) | What vLLM does on preemption today, at a pinned commit |
| [positioning.md](docs/positioning.md), [sota-2026.md](docs/sota-2026.md) | Related work and where this fits |
| [simulator.md](docs/simulator.md) | Cost model, planner and simulator |
| [phase1b-results.md](docs/phase1b-results.md) | Contention, hybrid policy, backpressure, equal memory (S) |
| [phase1c-results.md](docs/phase1c-results.md) | Related-work baselines and value at risk on the real trace (S) |
| [calibration.md](docs/calibration.md), [phase2-results.md](docs/phase2-results.md) | L40S calibration and the spot-notice measurement (M, C) |
| [phase3-design.md](docs/phase3-design.md), [phase3-results.md](docs/phase3-results.md) | Plugin design and GPU results, including the planner sweep (M) |
| [portability.md](docs/portability.md) | Notice length on AWS, GCP and Azure; what a second engine (SGLang) would need |
| [returnpred-results.md](docs/returnpred-results.md) | Learned return prediction (C) |
| [field-update-2026-12.md](docs/field-update-2026-12.md) | Related work posted Oct–Dec 2026 and what it changes |
| [notice-regimes.md](docs/notice-regimes.md) | First look: 0 / 30 / 120 s notices vs. limited write-behind (S) |
| [drain-collapse.md](docs/drain-collapse.md) | Does a drain push survivors into prefix-cache collapse, and does moving KV prevent it? (S; no) |
| [restore-profile-plan.md](docs/restore-profile-plan.md) | Planned profile of the slow restore path (not yet run) |

## Running it

CPU only (simulator, planner, tests):

```bash
uv venv -p 3.13 .venv && uv pip install -p .venv/bin/python -e ".[dev]"
.venv/bin/python -m pytest
.venv/bin/python -m kvevac.experiments all --seeds 6 --out results/phase1b
```

The real-trace experiments need the AgentX trace
([Hugging Face](https://huggingface.co/datasets/semianalysisai/cc-traces-weka-062126-256k),
Apache-2.0) saved as `data/raw/agentx.jsonl`. Each results doc lists its commands.

GPU runs use AWS: [jobs/README.md](jobs/README.md) covers the one-file CloudShell runner
(`jobs/aws/kvevac-aws.sh`), the IAM policy it needs, and what each run costs.

## Layout

```
kvevac/costmodel.py       restore vs recompute time, crossover
kvevac/planner.py         deadline-bounded evacuation knapsack
kvevac/flush.py           session plan -> prefix-ordered, deduplicated block flush order
kvevac/reuse.py           reuse estimators (fixed / recency / oracle)
kvevac/returnpred.py      learned return predictor
kvevac/workload.py        synthetic sessions (AgentX-calibrated) and real-trace loader
kvevac/sim.py             discrete-event fleet simulator
kvevac/experiments.py     experiments with paired 95% CIs
kvevac/calibration.py     fit cost-model constants from measurements
kvevac/characterize.py    per-node value at risk: hot/idle KV, rebuild cost
kvevac/measure/           prefill, interference and notice-timing measurement clients
kvevac/notice/            IMDSv2 mock, spot-notice watcher and handler
kvevac/vllm_plugin/       deadline write-back for vLLM's tiered KV offload
jobs/aws/                 AWS runners (single node, two node, planner sweep)
results/                  every result the docs and paper cite
scripts/figures.py        SVG figures from results JSON
scripts/build_viz.py      data for the results explorer (docs/viz/)
```

## Scope

This is not dynamic reparallelization (SpotServe), a new reuse predictor (CacheScout,
Continuum, CacheWise; the estimator is pluggable), or preemption prediction (Parcae).
It does not claim KV transfer generally beats recompute. ShuntServe measured the
opposite at short contexts, and the 8B results here agree.

MIT license, see [LICENSE](LICENSE).
