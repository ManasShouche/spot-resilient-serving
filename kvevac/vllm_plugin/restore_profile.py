"""Opt-in profiler for the restore path (tier -> CPU tier -> GPU), plus its analysis.

Off unless the environment variable KVEVAC_RESTORE_PROFILE names a file. Then the
profiled spec (kvevac.vllm_plugin.profiled) appends one JSON line per request from the
scheduler process ("kind": "request") and one per CPU->GPU load job from each GPU
worker process ("kind": "h2d"). With the variable unset, that spec builds the plain
DeadlineTieringOffloadingManager and leaves the worker untouched, so nothing changes.

Plain Python (no vLLM, no torch) so it can be unit-tested. Timestamps are wall-clock
`time.time()` so the scheduler process, the worker processes and the HTTP client on the
same host share one clock.

Stages of one restored request (vLLM 34051ad line refs in docs/restore-profile-plan.md):

    t_new          scheduler sees the request (manager.on_new_request)
    t_lookup_first first offload lookup for it; the fs tier answers RETRY until its
                   background thread has stat()ed the files over NFS
    t_promote_first first secondary-tier HIT: CPU slots reserved, promotion queued
    t_read_submit  promotion job handed to the fs tier's read pool (end of a step)
    t_read_done    promotion job seen finished (polled once per step); the tier also
                   reports the read task's own duration (read_io_s)
    t_admit        scheduler allocates GPU blocks and issues the CPU->GPU load
                   (manager.prepare_load)
    t_h2d_done     the worker reported the load finished (manager.complete_load)

Breakdown (see `breakdown`): lookup, file_read, host_copy, h2d, sched_wait, total.
"""

from __future__ import annotations

import json
import os
import statistics
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

ENV_VAR = "KVEVAC_RESTORE_PROFILE"
_OFF = {"", "0", "off", "false", "no"}


def profile_path(environ: Mapping[str, str] | None = None) -> Path | None:
    """The JSONL file to append to, or None when profiling is off (the default)."""
    raw = (os.environ if environ is None else environ).get(ENV_VAR, "").strip()
    return None if raw.lower() in _OFF else Path(raw)


class JsonlSink:
    """Appends one JSON object per line. Never raises: profiling must not break serving."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)

    def write(self, record: Mapping[str, Any]) -> None:
        line = (json.dumps(record, separators=(",", ":"), default=str) + "\n").encode()
        try:
            fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
            try:
                os.write(fd, line)  # one write per line: O_APPEND keeps lines whole
            finally:
                os.close(fd)
        except OSError:
            pass


# ----------------------------------------------------------------- scheduler side
@dataclass
class RequestTrace:
    req_id: str
    session: str | None = None
    t_new: float | None = None
    steps_at_new: int = 0
    t_lookup_first: float | None = None
    t_lookup_last: float | None = None
    lookups: dict[str, int] = field(default_factory=dict)
    t_promote_first: float | None = None
    t_promote_last: float | None = None
    promoted: int = 0
    promote_failed: int = 0
    t_read_submit_first: float | None = None
    t_read_submit_last: float | None = None
    read_jobs: int = 0
    read_keys_submitted: int = 0
    t_read_done_first: float | None = None
    t_read_done_last: float | None = None
    read_keys: int = 0
    read_io_s: float = 0.0
    read_bytes: int = 0
    read_failed_jobs: int = 0
    t_admit: float | None = None
    load_keys: int = 0
    t_h2d_done: float | None = None
    steps_at_h2d: int | None = None
    t_finished: float | None = None
    steps_at_finish: int | None = None


class RestoreRecorder:
    """Collects per-request restore timestamps from the manager's hooks."""

    def __init__(self, sink: JsonlSink | None, *, clock: Callable[[], float] = time.time,
                 process: str = "scheduler") -> None:
        self.sink = sink
        self.clock = clock
        self.process = process
        self.steps = 0
        self.traces: dict[str, RequestTrace] = {}

    def _trace(self, req_id: str) -> RequestTrace:
        trace = self.traces.get(req_id)
        if trace is None:
            trace = self.traces[req_id] = RequestTrace(req_id, steps_at_new=self.steps)
        return trace

    def on_new(self, req_id: str, session: str | None) -> None:
        trace = self._trace(req_id)
        trace.session = session
        trace.t_new = self.clock()
        trace.steps_at_new = self.steps

    def on_lookup(self, req_id: str, result: str) -> None:
        trace, now = self._trace(req_id), self.clock()
        if trace.t_lookup_first is None:
            trace.t_lookup_first = now
        trace.t_lookup_last = now
        trace.lookups[result] = trace.lookups.get(result, 0) + 1

    def on_promote(self, req_id: str, ok: bool) -> None:
        trace, now = self._trace(req_id), self.clock()
        if not ok:
            trace.promote_failed += 1
            return
        if trace.t_promote_first is None:
            trace.t_promote_first = now
        trace.t_promote_last = now
        trace.promoted += 1

    def on_read_submit(self, req_id: str, keys: int) -> None:
        trace, now = self._trace(req_id), self.clock()
        if trace.t_read_submit_first is None:
            trace.t_read_submit_first = now
        trace.t_read_submit_last = now
        trace.read_jobs += 1
        trace.read_keys_submitted += keys

    def on_read_done(self, req_id: str, keys: int, io_s: float | None, nbytes: int | None,
                     ok: bool) -> None:
        trace, now = self._trace(req_id), self.clock()
        if trace.t_read_done_first is None:
            trace.t_read_done_first = now
        trace.t_read_done_last = now
        trace.read_keys += keys
        trace.read_io_s += io_s or 0.0
        trace.read_bytes += nbytes or 0
        trace.read_failed_jobs += 0 if ok else 1

    def on_admit(self, req_id: str, keys: int) -> None:
        trace = self._trace(req_id)
        trace.t_admit = self.clock()
        trace.load_keys += keys

    def on_h2d_done(self, req_id: str) -> None:
        trace = self._trace(req_id)
        trace.t_h2d_done = self.clock()
        trace.steps_at_h2d = self.steps

    def on_step(self) -> None:
        self.steps += 1

    def on_finished(self, req_id: str) -> dict | None:
        trace = self.traces.pop(req_id, None)
        if trace is None:
            return None
        trace.t_finished = self.clock()
        trace.steps_at_finish = self.steps
        record = {"kind": "request", "process": self.process, "pid": os.getpid(),
                  **asdict(trace)}
        if self.sink is not None:
            self.sink.write(record)
        return record


# -------------------------------------------------------------------- worker side
def instrument_worker(worker: Any, sink: JsonlSink, *,
                      clock: Callable[[], float] = time.time) -> Any:
    """Wrap an OffloadingWorker's submit_load/get_finished to log each CPU->GPU job.

    The worker measures each transfer with CUDA events (TransferResult.transfer_time);
    we add the wall-clock submit time and the time the result was first seen.
    """
    region = getattr(worker, "_mmap_region", None)
    sink.write({"kind": "worker", "pid": os.getpid(), "t": clock(),
                "host_pinned": getattr(region, "is_pinned", None),
                "worker_class": type(worker).__name__})
    submit_load, get_finished = worker.submit_load, worker.get_finished
    pending: dict[int, float] = {}

    def profiled_submit_load(job_id: int, src_spec: Any, dst_spec: Any) -> bool:
        pending[job_id] = clock()
        return submit_load(job_id, src_spec, dst_spec)

    def profiled_get_finished() -> list:
        results = get_finished()
        for result in results:
            submitted = pending.pop(result.job_id, None)
            if submitted is None:
                continue  # a store (GPU->CPU) job
            sink.write({"kind": "h2d", "pid": os.getpid(), "job_id": result.job_id,
                        "t_submit": submitted, "t_seen": clock(),
                        "gpu_s": result.transfer_time, "bytes": result.transfer_size,
                        "success": result.success})
        return results

    worker.submit_load = profiled_submit_load
    worker.get_finished = profiled_get_finished
    return worker


# ------------------------------------------------------------------------ analysis
def load_profile(path: Path | str) -> tuple[list[dict], list[dict], list[dict]]:
    """(request records, h2d records, worker records) from a profile JSONL file."""
    requests, h2d, workers = [], [], []
    try:
        lines = Path(path).read_text().splitlines()
    except OSError:
        return requests, h2d, workers
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        {"request": requests, "h2d": h2d, "worker": workers}.get(
            record.get("kind"), []).append(record)
    return requests, h2d, workers


def _gap(later: float | None, earlier: float | None) -> float | None:
    if later is None or earlier is None:
        return None
    return round(later - earlier, 4)


def breakdown(req: Mapping[str, Any], client: Mapping[str, Any] | None = None,
              h2d: Iterable[Mapping[str, Any]] = ()) -> dict:
    """Per-request stage times in seconds (None where a stage did not happen).

    - lookup_s: first lookup -> first secondary-tier HIT (async existence checks).
    - file_read_s: promotion submitted -> last promotion job seen finished, i.e. the
      NFS reads into the CPU tier as the scheduler experiences them. read_io_s is the
      read pool's own time for those jobs; read_GBps = read_bytes / file_read_s.
    - host_copy_s: the fs tier reads straight into the (pinned, shared) CPU tier, so
      there is no separate host memcpy; what remains is the lag between the read
      threads finishing and the scheduler noticing (once per step) plus pool queueing:
      file_read_s - read_io_s.
    - h2d_s: GPU load issued -> load reported finished (scheduler view); h2d_gpu_s is
      the CUDA-event time of the matching worker jobs, h2d_GBps their bandwidth.
    - sched_wait_s: time the request waited on the scheduler rather than on I/O:
      arrival -> first lookup, first HIT -> read submitted, and last read seen -> GPU
      load issued.
    - after_load_s: load done -> first token (suffix prefill + first decode + HTTP).
    - api_s: client send -> scheduler arrival (tokenization, IPC).
    - total_s: the client's TTFT when given, else arrival -> load done.
    """
    t_new, t_admit, t_h2d = req.get("t_new"), req.get("t_admit"), req.get("t_h2d_done")
    file_read = _gap(req.get("t_read_done_last"), req.get("t_read_submit_first"))
    io_s = req.get("read_io_s") or 0.0
    parts = [_gap(req.get("t_lookup_first"), t_new),
             _gap(req.get("t_read_submit_first"), req.get("t_promote_first")),
             _gap(t_admit, req.get("t_read_done_last"))]
    window = [e for e in h2d
              if t_admit is not None and t_h2d is not None
              and t_admit - 0.05 <= e.get("t_submit", -1) <= t_h2d + 0.05]
    gpu_s = sum(e.get("gpu_s") or 0.0 for e in window)
    gpu_bytes = sum(e.get("bytes") or 0 for e in window)
    out: dict[str, Any] = {
        "session": req.get("session"),
        "read_keys": req.get("read_keys", 0),
        "load_keys": req.get("load_keys", 0),
        "read_bytes": req.get("read_bytes", 0),
        "lookups": req.get("lookups", {}),
        "steps_to_load": (req["steps_at_h2d"] - req.get("steps_at_new", 0)
                          if req.get("steps_at_h2d") is not None else None),
        "lookup_s": _gap(req.get("t_promote_first"), req.get("t_lookup_first")),
        "file_read_s": file_read,
        "read_io_s": round(io_s, 4) if req.get("read_jobs") else None,
        "read_GBps": (round(req.get("read_bytes", 0) / file_read / 1e9, 3)
                      if file_read else None),
        "host_copy_s": round(file_read - io_s, 4) if file_read is not None else None,
        "h2d_s": _gap(t_h2d, t_admit),
        "h2d_gpu_s": round(gpu_s, 4) if window else None,
        "h2d_GBps": round(gpu_bytes / gpu_s / 1e9, 2) if gpu_s > 0 else None,
        "sched_wait_s": (round(sum(p for p in parts if p is not None), 4)
                         if any(p is not None for p in parts) else None),
        "restore_s": _gap(t_h2d, t_new),
    }
    if client:
        sent, ttft = client.get("t_send"), client.get("ttft_s")
        first_token = sent + ttft if sent is not None and ttft is not None else None
        out["api_s"] = _gap(t_new, sent)
        out["after_load_s"] = _gap(first_token, t_h2d)
        out["total_s"] = ttft
    else:
        out["total_s"] = out["restore_s"]
    return out


STAGES = ("lookup_s", "file_read_s", "host_copy_s", "h2d_s", "sched_wait_s")

FIXES = {
    "lookup_s": "existence checks: the fs tier stats every chunk file over NFS in one "
                "background thread, a step at a time; batch them per directory, or trust "
                "the evacuating node's manifest of what it wrote and skip the stat",
    "file_read_s": "reads: the fs tier hands a request's whole promotion to ONE pool task "
                   "(fs/manager.py:276), so one thread opens and reads ~2 MiB files back "
                   "to back. Split the job into N tasks (parallel reads), use bigger "
                   "files (several chunks per file), and keep O_DIRECT",
    "host_copy_s": "completion lag: the scheduler polls finished reads once per step and "
                   "admits only when the whole promotion is done; finish chunk-by-chunk "
                   "and overlap the read with the H2D copy",
    "h2d_s": "host->GPU: check the CPU tier is pinned (worker record host_pinned) and "
             "the copy runs at ~20 GB/s; else pin it, or copy fewer bigger chunks",
    "sched_wait_s": "scheduler round trips: each hand-off waits for the next step; "
                    "fewer hand-offs (lookup+promotion in one step, admit on read done)",
}


def dominant_stage(bd: Mapping[str, Any]) -> str | None:
    """The stage that took longest, or None when nothing was restored."""
    timed = {s: bd.get(s) for s in STAGES if bd.get(s) is not None}
    if not timed:
        return None
    return max(timed, key=lambda s: timed[s])


def run_schedule(targets: list[int], runs: int) -> list[tuple[int, int, tuple[str, str]]]:
    """(run, target, mode order) for every measurement pair. Sizes are interleaved within
    a run, and which mode goes first alternates by run and by size, so slow drift
    (network credits, thermal) affects restore and recompute alike."""
    plan = []
    for run in range(runs):
        for idx, target in enumerate(targets):
            first_restore = (run + idx) % 2 == 0
            plan.append((run, target, ("restore", "recompute") if first_restore
                         else ("recompute", "restore")))
    return plan


def _stats(values: list[float]) -> dict:
    if not values:
        return {"n": 0}
    return {"n": len(values), "median": round(statistics.median(values), 4),
            "min": round(min(values), 4), "max": round(max(values), 4)}


def fit_line(xs: list[float], ys: list[float]) -> tuple[float, float] | None:
    """Least-squares (intercept, slope); None with fewer than two distinct x."""
    if len(xs) < 2 or len(set(xs)) < 2:
        return None
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True)) / sxx
    return my - slope * mx, slope


def break_even(kv_bytes_per_token: float, prefill_tokens_per_s: float,
               restore_bytes_per_s: float, t0_s: float = 0.0) -> dict:
    """When does restoring L tokens beat recomputing them?

    restore(L) = T0 + L*s/B, recompute(L) = L/R. Without T0 restore wins iff B > s*R
    (at every length); with T0 > 0 it wins only above L* = T0 / (1/R - s/B).
    """
    s, r, b = kv_bytes_per_token, prefill_tokens_per_s, restore_bytes_per_s
    needed = s * r
    gain = 1.0 / r - s / b
    if gain <= 0:
        min_tokens = None
    else:
        min_tokens = t0_s / gain
    return {"needed_Bps": needed, "bandwidth_ok": b > needed,
            "min_tokens": round(min_tokens, 1) if min_tokens is not None else None}


def summarize(rows: list[Mapping[str, Any]], *, kv_bytes_per_token: int = 131072) -> dict:
    """Aggregate measurement rows (one per request) into per-size medians, the parity
    count, the dominant restore stage and an empirical crossover length.

    A row has: target, run, mode ("restore"/"recompute"), prompt_tokens, ttft_s, text,
    and for restores a "breakdown" dict and "valid" flag.
    """
    by_target: dict[int, dict] = {}
    for target in sorted({int(r["target"]) for r in rows}):
        sel = [r for r in rows if int(r["target"]) == target]
        restore = [r for r in sel if r["mode"] == "restore" and r.get("valid", True)]
        cold = [r for r in sel if r["mode"] == "recompute" and r.get("valid", True)]
        entry: dict[str, Any] = {
            "prompt_tokens": max((r.get("prompt_tokens") or 0 for r in sel), default=0),
            "restore_ttft": _stats([r["ttft_s"] for r in restore]),
            "recompute_ttft": _stats([r["ttft_s"] for r in cold]),
        }
        if restore and cold:
            entry["speedup"] = round(entry["recompute_ttft"]["median"]
                                     / max(1e-9, entry["restore_ttft"]["median"]), 3)
        pairs: dict[int, dict[str, str]] = {}
        for r in sel:
            pairs.setdefault(int(r["run"]), {})[r["mode"]] = r.get("text", "")
        matched = [p["restore"] == p["recompute"] for p in pairs.values()
                   if "restore" in p and "recompute" in p]
        entry["parity"] = f"{sum(matched)}/{len(matched)}"
        stages = {s: _stats([r["breakdown"][s] for r in restore
                             if r.get("breakdown") and r["breakdown"].get(s) is not None])
                  for s in (*STAGES, "read_io_s", "read_GBps", "h2d_gpu_s", "h2d_GBps",
                            "after_load_s", "api_s")}
        entry["restore_stages"] = stages
        medians = {s: stages[s].get("median") for s in STAGES if stages[s].get("n")}
        entry["dominant_stage"] = max(medians, key=lambda s: medians[s]) if medians else None
        by_target[target] = entry
    out: dict[str, Any] = {"by_target": by_target}
    fits = {}
    for mode in ("restore", "recompute"):
        sel = [r for r in rows if r["mode"] == mode and r.get("valid", True)
               and r.get("prompt_tokens")]
        fits[mode] = fit_line([float(r["prompt_tokens"]) for r in sel],
                              [float(r["ttft_s"]) for r in sel])
    out["fit"] = {m: ({"intercept_s": round(f[0], 4), "s_per_token": f[1]} if f else None)
                  for m, f in fits.items()}
    if fits["restore"] and fits["recompute"]:
        (a_r, b_r), (a_c, b_c) = fits["restore"], fits["recompute"]
        out["crossover_tokens"] = (round((a_r - a_c) / (b_c - b_r))
                                   if b_c > b_r else None)
        out["effective_restore_GBps"] = (round(kv_bytes_per_token / b_r / 1e9, 3)
                                         if b_r > 0 else None)
        out["effective_prefill_tok_s"] = round(1.0 / b_c) if b_c > 0 else None
    dominant = [e["dominant_stage"] for e in by_target.values() if e.get("dominant_stage")]
    if dominant:
        top = max(set(dominant), key=dominant.count)
        out["dominant_stage"] = top
        out["suggested_fix"] = FIXES[top]
    return out


def report(result: Mapping[str, Any]) -> str:
    """A short text table of a restore-profile.json summary."""
    lines = ["target  tokens  restore  recompute  speedup  parity  dominant   "
             "lookup  read  host  h2d  wait  read GB/s"]
    for target, e in sorted(result.get("summary", {}).get("by_target", {}).items(),
                            key=lambda kv: int(kv[0])):
        st = e.get("restore_stages", {})

        def med(name: str, st: dict = st) -> str:
            v = st.get(name, {}).get("median")
            return "-" if v is None else f"{v:.2f}"

        lines.append(
            f"{int(target):>6}  {e.get('prompt_tokens', 0):>6}  "
            f"{e['restore_ttft'].get('median', float('nan')):>7.2f}  "
            f"{e['recompute_ttft'].get('median', float('nan')):>9.2f}  "
            f"{e.get('speedup', float('nan')):>7.2f}  {e.get('parity', '-'):>6}  "
            f"{(e.get('dominant_stage') or '-'):<10} {med('lookup_s'):>6} "
            f"{med('file_read_s'):>5} {med('host_copy_s'):>5} {med('h2d_s'):>4} "
            f"{med('sched_wait_s'):>5} {med('read_GBps'):>9}")
    summary = result.get("summary", {})
    for key in ("crossover_tokens", "effective_restore_GBps", "effective_prefill_tok_s",
                "dominant_stage", "suggested_fix"):
        if key in summary:
            lines.append(f"{key}: {summary[key]}")
    return "\n".join(lines)


if __name__ == "__main__":
    import sys

    print(report(json.loads(Path(sys.argv[1]).read_text())))
