# Field update, December 2026

*Survey of work posted between October and 23 December 2026, done to decide where the
research goes next. It updates [positioning.md](positioning.md) (7 October 2026).*

**How far this was checked.** arxiv.org and most venue sites were not reachable from the
session that wrote this, so **no full text was read**. Each entry is marked:

- **[confirmed]**: title, ID and gist confirmed from an index entry that points at the
  primary page (arXiv listing, GitHub issue, official docs).
- **[snippet]**: seen only in search snippets or third-party lists. **Do not cite until
  the primary page has been opened.** Earlier drafts of this paper cited invented titles,
  so this rule is not optional.

## 1. Verdict

1. **No paper has published our claim.** Nothing found evacuates idle agent-session KV
   within a termination notice and restores it instead of re-prefilling.
2. **Production is converging on the mechanism.** SGLang issue #57723 (filed mid-December
   2026, a proposal with no implementation yet) asks for exactly our mechanism in-tree.
   It is concurrent work, so we cite it. It also sets a clock: a naive version may ship
   in 2027. What it lacks, and what we can supply, is *when* it pays off (notice length,
   bandwidth, model and GPU) and measured numbers.
3. **The notice is shorter than we assumed on two of three clouds.** GCP Spot VMs default
   to *no* dedicated notice: preemption is followed by a best-effort shutdown of up to
   30 s, and a 120 s notice is an opt-in setting (Preview in some versions of the docs).
   Azure Spot gives 30 s. AWS's 120 s is the generous case. Our own trace result
   recovers 46–49% of recompute at 120 s but only 8–15% at 30 s. **So evacuation alone
   is an AWS answer.** A general answer has to say what to do at W = 0 and W = 30 s.
4. **Agent KV now lives across tiers by default** (DRAM, NVMe, shared filesystems). llm-d
   documents that KV offloaded to a shared filesystem survives node failures. That makes
   continuous write-behind to a store the baseline to beat, not a strawman.
5. **Agent-KV papers have multiplied, all on a live node.** About a dozen new systems
   (retention, prefetch, eviction, compiler-guided lifetimes) treat idle-session KV as an
   eviction or tiering problem. None handles node loss. Several new production traces
   now measure idle gaps in minutes, which supports our premise.

## 2. Closest work

| Work | What it does | Overlap | Status |
|---|---|---|---|
| Mooncake RFC #5681, "[RFC]: [Store] Migration on Store Exit" (19 Nov 2026), with open PRs #5655, #5656, #5678, #5679, #5682 | When a Mooncake *store* node leaves (scale-down, eviction, **spot reclamation**), move its hottest objects to peers during the 30–60 s grace window instead of dropping them. RFC reports losing the segment costs 11.3% of hits (conversation) and 7.2% (tool agent); moving 5% of it recovers 30.4% / 22.1% of that loss. #5655 was approved by a collaborator on 14 Dec. | **Mechanism, concurrent, closest.** Store tier, hit-rate replay only; no serving-node sessions, no effect on survivors' load. | [confirmed] via GitHub pages |
| SGLang issue #57723, "[Feature] KV-preserving drain: move idle session KV to surviving workers before a worker shuts down" | On SIGTERM or an admin shutdown, push idle sessions' prefix KV into a surviving worker's HiCache host pool, most recently active first, until a deadline. Proposal only. | **Mechanism, concurrent.** No spot notice model, no measurement, no answer for short notice. | [confirmed] |
| *Bridging Agent Semantics with Spot Capacity: An Elastic and Recoverable Service Model* (SemSpot), arXiv 2608.29581, M. Yu, Aug 2026 | Service model: providers offer short-lived spot capacity to agents with a completion probability and a failure-notification deadline; failed attempts fall back to firm capacity. Evaluated by auditing 1,535 agent cases, not a serving system. | **Framing.** Spot plus agents plus a notice, at the pricing/service level, for in-flight requests. | [confirmed] abstract |
| llm-d KV offloader to a shared filesystem | Write-behind of KV to shared storage; docs say it survives pod restarts and node failures. | **Baseline.** This is the write-through family we compared against in simulation. | [snippet] docs not opened |
| ShuntServe, arXiv 2606.18600 | Spot serving; argues KV transfer within the grace period is impractical because the new instance is not ready, so it recomputes. | Counter-position. Our target is an *already running* peer or store. | [confirmed] earlier |
| MorphCloud-LLM, MDPI *Electronics* 15(17), 2026 | Preemption predictor plus incremental KV checkpointing on spot, simulated preemptions. | In-flight requests only. | [snippet] |
| GitHub `shawnt1790/Preemption-KV-cache-preservation` | Course project (Nov–Dec 2026): vLLM + LMCache on a GCP L4; flush on notice vs write-through vs hybrid; restart on the same VM. | Mechanism, student project, no paper. | [snippet] not found again in a second search |
| Dynamo fast recovery, arXiv 2609.25451 | Engine-crash recovery where the GPU survives. | Opposite failure case. | [snippet] |
| *Measuring Session State Recovery for Crashed LLM Agents*, arXiv 2612.00477 | Agent-level recovery from crashes. | Motivation only. | [snippet] |

## 2b. Prefix-cache metastability (new since October)

- *Bursts That Outlast Themselves: Persistent Degradation in Prefix-Cached Agent Serving*,
  arXiv 2611.13412 (Nov 2026). [confirmed, full text] Closed-loop agent sessions on
  vLLM/MI300X: a 5-minute burst leaves the server at ~10% hit ratio and half throughput
  for the rest of the run (9 of 12 pairs, none in reverse). A full prefix-cache flush
  alone degraded 1 of 5 runs. Throttling admissions recovered 2 of 8; a gateway
  *budgeter* that bounds active sessions' resident KV to the pool (admit ≤ 0.75 C, park
  > 0.95 C) recovered 17 of 17 and prevented every collapse tested. One replica; node
  loss and drains not tested. No code release found.
- *When Cache Pressure Becomes a Trap: Metastability in Agent Serving*, arXiv 2611.02543,
  and *Inside the Trap: A Renewal Law for Prefix-Cache Collapse in LLM Agent Serving*,
  arXiv 2611.08902. [confirmed, abstracts] Same phenomenon; session caps prevent it.
- **Implication for us:** a drain is a burst for the survivors, so it could trigger this
  regime. Our simulator test of that question is in `docs/drain-collapse.md`.

## 3. Production systems

- **vLLM.** RFC #57103 "Programmable KV Cache: Composable Policies for Agentic Serving"
  (the follow-up to the AgentX post), plus related session-aware RFCs #51428 and #52113.
  None handles node loss. No vLLM PR was found that drains KV to a store on shutdown.
  Blog posts on 12 October (bi-directional KV transfer for multi-turn agents) and
  23 November (agentic KV on NVMe). [snippet]
- **NVIDIA Dynamo.** Graceful shutdown drains *requests*; per its docs it does not preserve
  KV. Request migration recomputes KV on the new worker. [snippet]
- **Mooncake.** Multi-replica store RFC (#2910) and a synchronous-replica PR in review.
  Durability is immature. [snippet]

## 4. New traces (for the real-trace study)

| Trace | Size | Released | Status |
|---|---|---|---|
| *A Large-Scale Characterization of Human-Driven Agentic Workloads* (FreeInference), arXiv 2612.11778 | ~12k sessions, 3.7 months, 13 agent harnesses | yes (GitHub HarvardMadSys / HF) | [confirmed] paper; size from snippet |
| *TraceLab: Characterizing Coding Agent Workloads for LLM Serving*, arXiv 2606.30560 (UW) | ~4.3k Claude Code and Codex sessions | yes (`uw-syfi/TraceLab`) | [confirmed] |
| *Agentic Coding in the Wild: Characterizing GitHub Copilot Traces at Production Scale* (Microsoft), arXiv 2608.00101 | 819M conversations, 5.7B LLM calls (stats only) | release unclear | [confirmed] abstract: minutes-long idle periods between turns; an idle-time predictor captures 87–89% of idle time |
| *Understanding KV Residency in Production-Scale Agentic LLM Workloads*, arXiv 2610.22863 | M365 workloads | generator planned | [confirmed] title |

## 5. Transfer vs recompute

GQA lowers the bandwidth at which moving KV beats recomputing it (one snippet reports
roughly 9–14 Gbps per stream for a 70B GQA model, arXiv 2608.14967), and new KV codecs
encode once and decode at any rate (EmbedKV, arXiv 2612.30841). Both work against
ShuntServe's position. A closed-form critical ratio for KV offloading appears in
*Understanding Bottlenecks for Efficiently Serving LLM Inference With KV Offloading*,
arXiv 2601.19910, but that κ_crit is about offloaded prefill becoming memory-bound, not
load vs recompute. The load-vs-recompute rule is in *When the KV Cache Is Slower Than the
GPU: Scaling Remote KV Tiers for Context-Parallel Prefill*, arXiv 2610.21500 [confirmed,
full text]: ignoring a fixed per-hit cost, loading pays off iff bandwidth B > s·R (KV bytes
per token × prefill tokens/s); with the fixed cost, recompute wins below some length at
any bandwidth. Our `kvevac/costmodel.py` has the same form. For Llama-3.1-8B on an L40S
(128 KiB/token, ~6.4k tok/s effective at 57k tokens) B* ≈ 0.85 GB/s, which is why our
~0.9 GB/s restore path sits at parity.

## 6. What this means for the project

The claim survives, but **"evacuate within the notice" is now an AWS-only answer and a
proposed SGLang feature**. The research question that is still open, general across
clouds, and testable on this budget is:

> *How much session KV does each provider's notice save, and how little continuous
> write-behind is needed to cover the rest?*

That turns the earlier simulator result (hybrid beats write-through under a shared-store
budget, `phase1b-results.md` §4) into the main line, checked on three public real traces
and at W = 0, 30 and 120 s. See `docs/notice-regimes.md` for the first look.

## 7. Verify before citing

Open the primary page for every [snippet] item before it goes into `refs.bib`. Priority:
SGLang #57723 (and watch for an implementation PR), SemSpot full text, the llm-d
shared-filesystem doc, the GCP and Azure spot docs, arXiv 2601.19910, and the FreeInference
and TraceLab trace licences.
