# Notice regimes: what each provider's notice buys once write-behind is limited

*First look, 23 December 2026. Simulated (S) with the L40S prefill calibration;
synthetic AgentX-calibrated workload, 8 seeds. The real-trace version is still to run.*

**Why this experiment.** The field update ([field-update-2026-12.md](field-update-2026-12.md))
found that only AWS gives a 120 s notice by default. GCP Spot defaults to no dedicated
notice (a best-effort shutdown of up to 30 s, with 120 s as an opt-in), and Azure gives
30 s. So the question is no longer "does evacuation work within 120 s" but "what does
each notice add on top of continuous write-behind to a store, when the store's write
bandwidth is shared?"

**Setup.** `python -m kvevac.experiments notice_regimes --seeds 8 --calibration
results/phase2/l40s-us-east-2-20261007/prefill.json` (raw output:
`results/notice_regimes/`). Replicas live on a store tier and must be fetched back on
failover. Per-node write budgets: unlimited, 83 MB/s (one ~1 GB/s store shared by 12
nodes) and 25 MB/s. W = 0 s (GCP default), 30 s (Azure, GCP shutdown window), 120 s
(AWS). Numbers are reclaim-induced excess prefill vs. doing nothing (lower is better).

| write budget per node | W | evacuate only | write-behind only | hybrid |
|---|---|---|---|---|
| unlimited | 0 s | 0% | −69% | −69% |
| unlimited | 30 s | −32% | −73% | −77% |
| unlimited | 120 s | −44% | −59% | −70% |
| 83 MB/s | 0 s | 0% | −37% | −37% |
| 83 MB/s | 30 s | −32% | −46% | −51% |
| 83 MB/s | 120 s | −44% | −27% | −56% |
| 25 MB/s | 0 s | 0% | −21% | −21% |
| 25 MB/s | 30 s | −32% | −26% | −41% |
| 25 MB/s | 120 s | −44% | −16% | −62% |

95% CIs on these differences are wide, about ±20–30 points (see the raw table), so
read the pattern, not single cells.

**What it suggests (S, synthetic, to be checked on real traces):**

1. **At W = 0 only write-behind helps, and the shared budget caps it.** It falls from
   −69% with unlimited bandwidth to −37% at 83 MB/s and −21% at 25 MB/s. That gap is
   the room left for a smarter write-behind (which sessions to write first while the
   budget is scarce, using idle gaps that last minutes).
2. **The notice is worth most exactly when write bandwidth is scarce.** At 25 MB/s,
   hybrid beats write-behind alone by about 15 points at 30 s and about 45 points at
   120 s.
3. **With unlimited write bandwidth the notice adds little** (−69% → −70–77%). If a
   deployment really can write everything behind, evacuation is a minor add-on. This
   is the outcome that would weaken the paper, and it has to be reported.
4. Two oddities to resolve before trusting the table: write-behind alone varies with W
   (it should not depend on the notice), and the recompute baseline differs between W
   values. Both are probably seed-level noise in which turns overlap a reclaim, but
   they need more seeds or a common random-number check.

**Known gap.** The synthetic generator recovers −32% at 30 s, while the real AgentX
trace gave only 8–15% for evacuation at 30 s. The synthetic workload overstates short
notices, so the real-trace run (AgentX on the Mac, plus TraceLab and FreeInference) is
the result that counts.
