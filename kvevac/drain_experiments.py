"""Experiments for `kvevac.drainsim`: reproduce burst collapse, then drain a replica.

    python -m kvevac.drain_experiments repro --seeds 20
    python -m kvevac.drain_experiments drain --seeds 20

Every arm of a seed shares the same arrivals and think times (common random numbers),
so differences are paired. Simulated (S): a closed-loop caricature calibrated on the
Qwen3-8B / MI300X numbers in arXiv 2611.13412, not on our hardware.
"""

from __future__ import annotations

import argparse
import json
import statistics
from multiprocessing import Pool
from pathlib import Path

from kvevac.drainsim import (DrainConfig, Move, goodput, persistently_degraded, run,
                             with_)

DRAIN_MIN = 30
WINDOW_MIN = 20


def ci95(xs: list[float]) -> tuple[float, float]:
    m = statistics.mean(xs)
    if len(xs) < 2:
        return m, 0.0
    return m, 1.96 * statistics.stdev(xs) / len(xs) ** 0.5


# ------------------------------------------------------------------ reproduction
def _repro_job(args):
    rate, seed = args
    base = DrainConfig(replicas=1, rate_per_replica=rate)
    a, b = run(base, seed), run(with_(base, burst_at_s=15 * 60), seed)
    return rate, persistently_degraded(a, 15), persistently_degraded(b, 15)


def repro(seeds: int, jobs: int) -> str:
    rates = (0.020, 0.025, 0.030, 0.035, 0.040)
    with Pool(jobs) as pool:
        rows = pool.map(_repro_job, [(r, s) for r in rates for s in range(seeds)])
    out = ["| arrival rate (sessions/s) | burst only degraded | twin only | both | neither |",
           "|---|---|---|---|---|"]
    for r in rates:
        sub = [(a, b) for rate, a, b in rows if rate == r]
        out.append(f"| {r:.3f} | {sum(b and not a for a, b in sub)} | "
                   f"{sum(a and not b for a, b in sub)} | {sum(a and b for a, b in sub)} | "
                   f"{sum(not a and not b for a, b in sub)} |")
    return "\n".join(out)


# ------------------------------------------------------------------ drain
ARMS = {
    "A no drain": dict(drain_at_s=None),
    "B drain, move nothing": dict(move=Move.NONE),
    "C drain, move 25% (recent first)": dict(move=Move.RECENT, move_fraction=0.25),
    "D drain, move all that fits in notice (recent first)": dict(move=Move.RECENT),
    "D' drain, move only into free space": dict(move=Move.FIT),
    "E drain, budgeter, move nothing": dict(move=Move.NONE, budgeter=True),
    "F drain, budgeter + move all": dict(move=Move.RECENT, budgeter=True),
}


def _drain_job(args):
    rate, notice, delay, seed = args
    base = DrainConfig(replicas=3, rate_per_replica=rate, drain_at_s=DRAIN_MIN * 60,
                       notice_s=notice, replacement_delay_s=delay)
    out = {}
    for name, kw in ARMS.items():
        res = run(with_(base, **kw), seed)
        end = len(res.completed) - 1
        out[name] = dict(
            good_window=goodput(res, DRAIN_MIN, DRAIN_MIN + WINDOW_MIN),
            good_tail=goodput(res, end - 10, end),
            degraded=persistently_degraded(res, DRAIN_MIN),
            moved_gb=res.moved_tokens * base.kv_bytes_per_token / 1e9,
            evicted=res.evicted_by_move,
            rehomed_hit=(res.rehomed_hits, res.rehomed_lookups),
        )
    return rate, notice, delay, seed, out


def drain(seeds: int, jobs: int, rates=(0.025, 0.030, 0.035), notices=(30.0, 120.0),
          delays=(300.0, 900.0)):
    tasks = [(r, w, d, s) for r in rates for w in notices for d in delays
             for s in range(seeds)]
    with Pool(jobs) as pool:
        rows = pool.map(_drain_job, tasks)
    lines = ["| per-replica rate | notice | replacement after | arm | goodput lost, 20 min after drain (% of A) "
             "| collapsed (tail < 70% of A) | persistently degraded | moved GB | "
             "survivor sessions evicted by moves |", "|---|---|---|---|---|---|---|---|---|"]
    for r, w, d in ((r, w, d) for r in rates for w in notices for d in delays):
        if True:
            sub = [o for rate, notice, delay, _, o in rows
                   if rate == r and notice == w and delay == d]
            for arm in ARMS:
                lost = [100 * (1 - o[arm]["good_window"] / o["A no drain"]["good_window"])
                        for o in sub]
                collapsed = sum(o[arm]["good_tail"] < 0.7 * o["A no drain"]["good_tail"]
                                for o in sub)
                m, h = ci95(lost)
                lines.append(
                    f"| {r:.3f} | {w:g} s | {d:g} s | {arm} | {m:+.1f} ± {h:.1f} | {collapsed}/{len(sub)} | "
                    f"{sum(o[arm]['degraded'] for o in sub)}/{len(sub)} | "
                    f"{statistics.mean(o[arm]['moved_gb'] for o in sub):.0f} | "
                    f"{statistics.mean(o[arm]['evicted'] for o in sub):.1f} |")
    return "\n".join(lines), rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("experiment", choices=["repro", "drain"])
    ap.add_argument("--seeds", type=int, default=20)
    ap.add_argument("--jobs", type=int, default=4)
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    if args.experiment == "repro":
        table, raw = repro(args.seeds, args.jobs), None
    else:
        table, raw = drain(args.seeds, args.jobs)
    print(table)
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / f"{args.experiment}.md").write_text(table + "\n")
        if raw is not None:
            (args.out / f"{args.experiment}.json").write_text(json.dumps(raw))


if __name__ == "__main__":
    main()
