# Does losing a drained node's session KV push survivors into collapse?

*23 December 2026. Simulated (S): a closed-loop caricature calibrated on the published
Qwen3-8B / MI300X numbers of arXiv 2611.13412, not on our hardware. Code:
`kvevac/drainsim.py`, `kvevac/drain_experiments.py`. Raw output: `results/drainsim/`.*

## Question and gate

A proposed follow-on asked: when a replica drains on a spot reclaim and a cold
replacement joins later, does losing the drained replica's idle-session KV push the
survivors into the persistent degraded regime of arXiv 2611.13412, and what is the least
KV that must be moved to prevent it? If so, evacuation would matter for fleet
*stability* even where restoring one session is no faster than recomputing it.

The plan's stop rule was: if the simulator shows no collapse caused by cache loss, don't
force it.

## Why a new simulator

The existing `kvevac/sim.py` cannot answer this. With line references at the time of
writing:

- **Not closed-loop.** The next turn is scheduled at
  `max(now, session.start_s + turn.offset_s)` (`sim.py`, `_on_finish`), so a slow
  response compresses think time instead of stretching the session, and a backlog
  cannot feed itself.
- **Decode does not compete.** Prefill is serialized per node (`node.prefill_free_at`
  in `_on_turn`); decode is a fixed per-request delay.
- **Eviction exists but there is no admission control.** `_insert` evicts idle sessions
  LRU when a node's cache is full, but nothing limits how many sessions are active.

Changing these would change every existing result, so `drainsim.py` is a separate module
and `sim.py` is untouched.

`drainsim.py` models each replica as one FCFS GPU work server. A turn costs
`0.146 ms × (prefilled tokens) [− 0.06 s on a full miss] + 0.62 s` of server time, then
6 s of decode latency off the server. The KV pool holds 400K tokens, with LRU over idle
sessions and running turns pinned. Sessions arrive as a Poisson process and run 25 turns
in a closed loop with exponential 5 s think time. Context starts at 6K tokens and grows
by 1.3K tokens per turn. The 0.62 s decode share is set so cache-warm capacity is about
0.05 sessions/s, the paper's value. The budgeter is the paper's: admit while resident
demand ≤ 0.75 × pool, park sessions at a turn boundary above 0.95 × pool.

## Gate passed: the published collapse reproduces

One replica, a 2.5× arrival burst for 5 minutes at minute 15, 90-minute runs, 20 paired
seeds (`results/drainsim/repro.md`):

| arrival rate (sessions/s) | burst run only degraded | twin only | both | neither |
|---|---|---|---|---|
| 0.020 | 2 | 0 | 0 | 18 |
| 0.025 | 12 | 0 | 0 | 8 |
| 0.030 | 11 | 0 | 6 | 3 |
| 0.035 | 6 | 0 | 14 | 0 |

The pattern matches the paper (9 burst-only, 0 twin-only and 2 both, of 12 pairs at
0.035). One difference: our model tips at a roughly 15% lower load. Its no-burst twins
start degrading on their own at 0.030, while the paper's were mostly healthy at 0.035.
Nothing was tuned to produce collapse.

## Result: drains do cause collapse, but cache loss is not why

Three replicas, least-sessions routing. One replica drains at minute 30 and a cold
replacement joins 300 s or 900 s later. Goodput is completed turns. Each cell is 20
paired seeds with shared arrivals, so differences are within-seed. Full table:
`results/drainsim/drain.md`. 30 s notice shown; 120 s looks the same.

| per-replica load | replacement after | move nothing | move all that fits (most recent first) | budgeter, move nothing | budgeter + move all |
|---|---|---|---|---|---|
| 0.025 | 900 s | +1.7% lost, 1/20 collapsed | +1.9%, 1/20 | +0.1%, 0/20 | +0.0%, 0/20 |
| 0.030 | 300 s | +5.6%, 3/20 | +4.0%, 2/20 | +0.1%, 0/20 | +0.0%, 0/20 |
| 0.030 | 900 s | +18.9%, 10/20 | +19.8%, 12/20 | +2.2%, 0/20 | +2.5%, 0/20 |
| 0.035 | 300 s | +29.8%, 12/20 | +29.2%, 12/20 | +0.5%, 0/20 | +0.6%, 0/20 |
| 0.035 | 900 s | +44.4%, 18/20 | +42.3%, 18/20 | +8.7%, 0/20 | +8.7%, 0/20 |

"Lost" is goodput lost in the 20 minutes after the drain, relative to the no-drain twin.
"Collapsed" means goodput over the last 10 minutes was below 70% of the twin's.

1. **Drains trigger the metastable regime near capacity.** Collapse rates rise with
   load and with how long the replacement takes.
2. **Moving cache does not prevent it.** Moving everything the notice allows, or 25%,
   or only into free space, changes goodput loss by at most about 3.5 points, well
   inside the confidence intervals (±4–10 points). It never changes the collapse count
   by more than 2 runs in 20, in either direction. The collapse comes from losing a third of the
   capacity until the replacement is warm, not from the lost KV.
3. **Admission control prevents every collapse** (0 of 480 budgeter runs across all
   cells), with or without moving cache. Moving cache on top of it adds nothing
   measurable.
4. **Why moving matters so little here.** With the paper's workload (25 turns, about 5
   minutes per session) a drained replica holds only about 8–10 sessions and
   0.1–0.2 M tokens of idle KV, and about half of the moved sessions get a hit on the
   survivor. Moved KV never had to evict a survivor's session, so the "saving
   everything overloads the survivors" twist did not appear either.

## Verdict

**The hypothesis fails in simulation.** By the plan's own stop rule we should not run
the three-node AWS sweep. That saves the $70–150 the plan estimated, which is more than
the remaining $50 cap allowed anyway. The finding still says something useful for the
paper: for fleet stability after a reclaim, admission control is the lever. Evacuation's
value is the per-session recompute it saves (our earlier results), not stability.

**What could overturn this:**
- Much longer sessions (AgentX: median 70 requests, 1.8 h, ~89k-token contexts). A
  drained node then holds a larger share of hard-to-rebuild state. Under our 400K pool
  those settings overload the no-drain baseline too (the 75-turn check), so this needs a
  pool and load sized for long contexts.
- Batching. FCFS overstates head-of-line blocking compared with continuous batching.
- Survivors that are already near the budgeter's admit threshold, where moved KV
  competes with parked sessions.

**Sizing repeats, if a hardware test is ever run:** an event that happens in 1 of 5
runs is absent from 5 runs 33% of the time (0.8⁵). Seeing at least one with 95%
probability needs 14 runs per arm, and telling 20% from 60% apart needs about 20.
