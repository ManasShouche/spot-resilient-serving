"""Collect the numbers the interactive explorer (docs/viz/) draws, from results/.

Everything the page shows comes from files already in results/, reduced with the same
functions the docs and paper use (paired CIs from kvevac.experiments, sweep scoring
from kvevac.planner_trials). The page itself does no statistics beyond the cost model.

Usage: python scripts/build_viz.py          # writes docs/viz/data.js
       python scripts/build_viz.py --check  # exit 1 if data.js is stale
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from datetime import datetime
from pathlib import Path

from kvevac.costmodel import RECOMPUTE_SETUP_S, recompute_s
from kvevac.experiments import paired
from kvevac.planner_trials import (
    KV_BYTES_PER_TOKEN,
    L40S_MEASURED,
    POLICIES,
    RESTORE_BPS,
    score,
)

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "results"
OUT = ROOT / "docs" / "viz" / "data.js"


def load(rel: str) -> dict | list:
    return json.loads((RESULTS / rel).read_text())


def _ts(stamp: str) -> float:
    return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()


# ------------------------------------------------------------------ notice timeline
def notice() -> dict:
    rel = "phase2/fis-notice-m7i-us-east-2-20261008"
    summary = load(f"{rel}/notice.json")[0]
    events = {}
    for line in (RESULTS / rel / "console-events.txt").read_text().splitlines():
        if "KVEVAC {" not in line:
            continue
        event = json.loads(line[line.index("{"):])
        if event["event"] in ("rebalance", "interruption"):
            events[event["event"]] = event
    t0 = _ts(events["interruption"]["at"])
    return {
        "source": f"results/{rel}/",
        "rebalance_s": round(_ts(events["rebalance"]["at"]) - t0, 2),
        "announced_s": summary["announced_notice_s"],
        "observed_s": summary["observed_lifetime_after_notice_s"],
        "heartbeats": summary["heartbeats"],
    }


def flush_run(rel: str, label: str, setup: str) -> dict:
    run = load(f"{rel}/phase3.json")
    flush = run["flush"]
    start = flush["started_unix"]
    per_token = flush["bytes_submitted"] / flush["keys_submitted"]  # bytes per key
    tokens = {s: run["turn1"][s]["prompt_tokens"] for s in run["sessions"]}
    return {
        "label": label, "setup": setup, "source": f"results/{rel}/",
        "notice_s": run.get("notice_s"),
        "deadline_s": round(run["deadline_unix"] - start, 2) if "deadline_unix" in run else None,
        "flush_s": round(flush["finished_unix"] - start, 2),
        "projected_s": round(flush["projected_finish_unix"] - start, 2),
        "GB": round(flush["bytes_submitted"] / 1e9, 2),
        "bytes_per_key": per_token,
        "planned": flush["sessions_planned"],
        "complete": flush["complete_sessions"],
        "partial": flush["partial_sessions"],
        "skipped": flush["skipped_sessions"],
        "tokens": tokens,
        "GB_by_session": {s: round(t * KV_BYTES_PER_TOKEN / 1e9, 2) for s, t in tokens.items()},
    }


# ------------------------------------------------------------------ restore vs recompute
def restore_points() -> list[dict]:
    runs = [
        ("phase3/two-node-peer-dram-20261008", "Llama-3.1-8B, L40S, peer DRAM over NFS"),
        ("phase3/tight-budget-l4-20261013", "Llama-3.1-8B, L4, 30 s notice (run 1)"),
        ("phase3/tight-budget-l4-repeat-20261013", "Llama-3.1-8B, L4, 30 s notice (run 2)"),
        ("phase3/mistral24b-l4-20261013", "Mistral-24B 4-bit (AWQ), L4"),
    ]
    out = []
    for rel, setup in runs:
        run = load(f"{rel}/phase3.json")
        flush = run["flush"]
        for session in run["restored"]:
            if session in flush["complete_sessions"]:
                state = "complete"
            elif session in flush.get("partial_sessions", {}):
                state = "partial"
            else:
                state = "skipped"
            out.append({
                "setup": setup, "source": f"results/{rel}/", "session": session,
                "tokens": run["cold"][session]["prompt_tokens"],
                "restored_s": run["restored"][session]["ttft_s"],
                "cold_s": run["cold"][session]["ttft_s"],
                "flush_state": state,
                "parity": run["output_parity"][session],
            })
    return out


def cost_model() -> dict:
    fit = load("phase2/l40s-us-east-2-20261007/fit.json")
    checks = [{"tokens": t, "recompute_s": round(recompute_s(t, L40S_MEASURED), 6)}
              for t in (1_000, 22_000, 54_000, 120_000)]
    return {
        "source": "results/phase2/l40s-us-east-2-20261007/fit.json",
        "setup_s": RECOMPUTE_SETUP_S,
        "prefill_tokens_per_s": L40S_MEASURED.prefill_tokens_per_s,
        "attention_knee_tokens": L40S_MEASURED.attention_knee_tokens,
        "fit_tokens_per_s": round(fit["tokens_per_s"], 1),
        "fit_knee_tokens": round(fit["attention_knee_tokens"], 1),
        "kv_bytes_per_token": KV_BYTES_PER_TOKEN,
        "restore_Bps": RESTORE_BPS,
        "python_checks": checks,
    }


# ------------------------------------------------------------------ planner sweep
def sweep() -> dict:
    rel = "phase3/planner-sweep-l40s-20261014"
    result = load(f"{rel}/planner_trials.json")
    scored = score(result)
    on_disk = load(f"{rel}/score.json")["summary"]
    if scored["summary"] != on_disk:
        raise SystemExit(f"re-scoring {rel} no longer matches score.json")
    value = {(r["snapshot"], r["link_MBps"], r["notice_s"], r["policy"]): r
             for r in scored["rows"]}
    trials = []
    for t in result["trials"]:
        key = (t["snapshot"], t["link_MBps"], t["notice_s"], t["policy"])
        row = value[key]
        trials.append({
            "snapshot": t["snapshot"], "link_MBps": t["link_MBps"],
            "notice_s": t["notice_s"], "policy": t["policy"],
            "order": [s for s, _ in t["report"].get("segments", [])],
            "planned": t["report"].get("sessions_planned", []),
            "saved_tokens": t["saved_tokens"],
            "keys_submitted": t["report"].get("keys_submitted", 0),
            "keys_on_time": t["report"].get("keys_on_time", 0),
            "value_s": row["value_s"], "possible_s": row["possible_s"], "rho": row["rho"],
        })
    snapshots = {}
    for snap, sessions in result["snapshots"].items():
        snapshots[snap] = {sid: {"tokens": s["prompt_tokens"] or s["tokens"],
                                 "idle_s": s["idle_s"], "returns": s["returns"]}
                           for sid, s in sessions.items()}
    return {
        "source": f"results/{rel}/",
        "policies": list(POLICIES),
        "notices_s": result["notices_s"], "links_MBps": result["links_MBps"],
        "link_GBps": result["link_GBps"],
        "snapshots": snapshots, "trials": trials,
        "summary": scored["summary"], "paired": scored["paired"],
    }


# ------------------------------------------------------------------ fleet simulation
FLEET_POLICIES = ["evacuate", "hybrid", "replicate", "inflight_replicate", "pool", "pool x2"]


def fleet() -> dict:
    rel = "phase2/calibrated-trace/baselines.json"
    data = load(rel)
    settings = []
    for name, per_seed in data.items():
        ref = [s["recompute"]["excess"] for s in per_seed]
        base = statistics.mean(ref)
        rows = []
        for policy in FLEET_POLICIES:
            vals = [s[policy]["excess"] for s in per_seed]
            delta, half = paired(vals, ref)
            rows.append({
                "policy": policy,
                "reduction_pct": round(-100 * delta / base, 1),
                "ci_pct": round(100 * half / base, 1),
                "replication_TB": round(statistics.mean(
                    s[policy]["replication_egress_GB"] for s in per_seed) / 1000, 2),
                "notice_TB": round(statistics.mean(
                    s[policy]["notice_egress_GB"] for s in per_seed) / 1000, 3),
            })
        settings.append({"name": name, "seeds": len(per_seed),
                         "baseline_gpu_s": round(base), "rows": rows})
    var = load("trace/value_at_risk.json")
    risk = {name: {"idle_share_p50": v["idle_share_of_GB"]["p50"],
                   "not_running_share_p50": v["not_running_share_of_GB"]["p50"],
                   "sessions_per_node_p50": v["sessions_per_node"]["p50"]}
            for name, v in var.items()}
    return {"source": f"results/{rel}", "settings": settings,
            "value_at_risk": risk, "value_at_risk_source": "results/trace/value_at_risk.json"}


def build() -> str:
    data = {
        "notice": notice(),
        "flushes": [
            flush_run("phase3/two-node-peer-dram-20261008", "Whole node fits",
                      "Llama-3.1-8B on an L40S, KV to a peer's DRAM over NFS"),
            flush_run("phase3/tight-budget-l4-20261013", "Deadline cuts the flush",
                      "Llama-3.1-8B on an L4, 30 s notice, egress capped at 320 Mbit/s"),
        ],
        "cost_model": cost_model(),
        "restore": restore_points(),
        "sweep": sweep(),
        "fleet": fleet(),
    }
    body = json.dumps(data, separators=(",", ":"), sort_keys=True)
    return ("// Generated by scripts/build_viz.py from results/. Do not edit by hand.\n"
            f"window.VIZ_DATA = {body};\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="fail if data.js is stale")
    args = parser.parse_args()
    text = build()
    if args.check:
        if not OUT.exists() or OUT.read_text() != text:
            print(f"{OUT.relative_to(ROOT)} is stale; run python scripts/build_viz.py")
            sys.exit(1)
        print(f"{OUT.relative_to(ROOT)} is up to date")
        return
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(text)
    print(f"wrote {OUT.relative_to(ROOT)} ({len(text) / 1024:.0f} KB)")


if __name__ == "__main__":
    main()
