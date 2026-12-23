"""Pure-Python parts of the restore profiler (kvevac.vllm_plugin.restore_profile)."""

import json
from types import SimpleNamespace

import pytest

from kvevac.vllm_plugin.restore_profile import (
    ENV_VAR,
    FIXES,
    JsonlSink,
    RestoreRecorder,
    break_even,
    breakdown,
    dominant_stage,
    fit_line,
    instrument_worker,
    load_profile,
    profile_path,
    report,
    run_schedule,
    summarize,
)


class Clock:
    def __init__(self) -> None:
        self.t = 100.0

    def __call__(self) -> float:
        return self.t


def test_profiling_is_off_unless_the_variable_names_a_file() -> None:
    assert profile_path({}) is None
    for off in ("", " ", "0", "off", "False", "no"):
        assert profile_path({ENV_VAR: off}) is None
    assert str(profile_path({ENV_VAR: "/tmp/p.jsonl"})) == "/tmp/p.jsonl"


def test_sink_appends_lines_and_never_raises(tmp_path) -> None:
    sink = JsonlSink(tmp_path / "p.jsonl")
    sink.write({"kind": "h2d", "a": 1})
    sink.write({"kind": "request", "b": 2})
    lines = (tmp_path / "p.jsonl").read_text().splitlines()
    assert [json.loads(x)["kind"] for x in lines] == ["h2d", "request"]
    JsonlSink(tmp_path / "missing-dir" / "p.jsonl").write({"x": 1})  # swallowed


def run_restore(rec: RestoreRecorder, clock: Clock) -> dict:
    """One restored request through the hooks in upstream's order."""
    rec.on_new("req-1", "s-long")
    clock.t = 100.1
    for _ in range(3):
        rec.on_lookup("req-1", "RETRY")  # fs tier still checking the files
    rec.on_step()
    clock.t = 100.4
    rec.on_lookup("req-1", "HIT_PENDING")
    rec.on_promote("req-1", True)
    rec.on_promote("req-1", True)
    rec.on_step()
    clock.t = 100.5
    rec.on_read_submit("req-1", 2)
    clock.t = 103.5
    rec.on_read_done("req-1", 2, 2.6, 4 << 20, True)
    rec.on_step()
    clock.t = 103.7
    rec.on_admit("req-1", 2)
    clock.t = 104.0
    rec.on_h2d_done("req-1")
    rec.on_step()
    clock.t = 105.0
    return rec.on_finished("req-1")


def test_recorder_writes_one_record_per_request(tmp_path) -> None:
    clock = Clock()
    rec = RestoreRecorder(JsonlSink(tmp_path / "p.jsonl"), clock=clock)
    record = run_restore(rec, clock)
    assert record["lookups"] == {"RETRY": 3, "HIT_PENDING": 1}
    assert record["promoted"] == 2 and record["read_jobs"] == 1
    assert record["read_keys"] == 2 and record["read_bytes"] == 4 << 20
    assert record["steps_at_h2d"] - record["steps_at_new"] == 3
    assert rec.traces == {}  # finished requests are dropped
    requests, h2d, workers = load_profile(tmp_path / "p.jsonl")
    assert len(requests) == 1 and requests[0]["session"] == "s-long"
    assert rec.on_finished("unknown") is None


def test_breakdown_splits_the_restore_into_stages() -> None:
    clock = Clock()
    record = run_restore(RestoreRecorder(None, clock=clock), clock)
    h2d = [{"t_submit": 103.71, "gpu_s": 0.2, "bytes": 4 << 20},
           {"t_submit": 50.0, "gpu_s": 9.0, "bytes": 1}]  # another request's job
    client = {"t_send": 99.95, "ttft_s": 5.3}
    bd = breakdown(record, client, h2d)
    assert bd["lookup_s"] == pytest.approx(0.3)
    assert bd["file_read_s"] == pytest.approx(3.0)
    assert bd["read_io_s"] == pytest.approx(2.6)
    assert bd["host_copy_s"] == pytest.approx(0.4)
    assert bd["h2d_s"] == pytest.approx(0.3)
    assert bd["h2d_gpu_s"] == pytest.approx(0.2)
    # arrival -> first lookup (0.1) + HIT -> submit (0.1) + read seen -> admitted (0.2)
    assert bd["sched_wait_s"] == pytest.approx(0.4)
    assert bd["api_s"] == pytest.approx(0.05)
    assert bd["after_load_s"] == pytest.approx(1.25)
    assert bd["total_s"] == 5.3
    assert bd["read_GBps"] == pytest.approx((4 << 20) / 3.0 / 1e9, abs=1e-3)
    assert dominant_stage(bd) == "file_read_s"
    assert "ONE pool task" in FIXES["file_read_s"]


def test_breakdown_of_a_recompute_has_no_io_stages() -> None:
    clock = Clock()
    rec = RestoreRecorder(None, clock=clock)
    rec.on_new("req-2", "cold")
    rec.on_lookup("req-2", "MISS")
    clock.t = 101.0
    bd = breakdown(rec.on_finished("req-2"))
    assert bd["read_keys"] == 0 and bd["file_read_s"] is None and bd["h2d_s"] is None
    assert dominant_stage(bd) == "sched_wait_s" or dominant_stage(bd) is None


def test_instrumented_worker_logs_only_loads(tmp_path) -> None:
    class Worker:
        _mmap_region = SimpleNamespace(is_pinned=True)

        def __init__(self) -> None:
            self.done = []

        def submit_load(self, job_id, src, dst):
            self.done.append(SimpleNamespace(job_id=job_id, success=True,
                                             transfer_time=0.5, transfer_size=1 << 30))
            return True

        def submit_store(self, job_id, src, dst):
            self.done.append(SimpleNamespace(job_id=job_id, success=True,
                                             transfer_time=0.1, transfer_size=1))
            return True

        def get_finished(self):
            out, self.done = self.done, []
            return out

    clock = Clock()
    worker = instrument_worker(Worker(), JsonlSink(tmp_path / "p.jsonl"), clock=clock)
    assert worker.submit_load(7, None, None) is True
    worker.submit_store(8, None, None)
    assert [r.job_id for r in worker.get_finished()] == [7, 8]  # results unchanged
    _, h2d, workers = load_profile(tmp_path / "p.jsonl")
    assert workers[0]["host_pinned"] is True
    assert [(e["job_id"], e["gpu_s"], e["bytes"]) for e in h2d] == [(7, 0.5, 1 << 30)]


def test_schedule_alternates_which_mode_goes_first() -> None:
    plan = run_schedule([8000, 22000], 3)
    assert len(plan) == 6
    firsts = [order[0] for _, _, order in plan]
    assert firsts == ["restore", "recompute", "recompute", "restore", "restore", "recompute"]
    for target in (8000, 22000):
        mine = [order[0] for _, t, order in plan if t == target]
        assert "restore" in mine and "recompute" in mine


def test_break_even_without_and_with_fixed_cost() -> None:
    s = 131072  # Llama-3.1-8B bf16 bytes/token
    r = 6300.0  # L40S prefill tokens/s (57k tokens in ~9 s)
    assert break_even(s, r, 0.5e9)["bandwidth_ok"] is False
    assert break_even(s, r, 0.5e9)["min_tokens"] is None  # never wins
    fast = break_even(s, r, 2e9)
    assert fast["bandwidth_ok"] and fast["min_tokens"] == 0.0
    with_t0 = break_even(s, r, 2e9, t0_s=0.5)
    gain = 1 / r - s / 2e9
    assert with_t0["min_tokens"] == pytest.approx(0.5 / gain, rel=1e-3)
    assert fit_line([1, 2, 3], [3, 5, 7]) == pytest.approx((1.0, 2.0))
    assert fit_line([1, 1], [1, 2]) is None


def rows_for(targets: dict[int, tuple[float, float]], runs: int = 3) -> list[dict]:
    rows = []
    for run in range(runs):
        for target, (restore, cold) in targets.items():
            bd = {"lookup_s": 0.1, "file_read_s": restore * 0.7, "host_copy_s": 0.05,
                  "h2d_s": 0.1, "sched_wait_s": 0.05, "read_GBps": 0.9}
            rows.append({"run": run, "target": target, "mode": "restore",
                         "prompt_tokens": target, "ttft_s": restore + 0.01 * run,
                         "text": "same", "breakdown": bd, "valid": True})
            rows.append({"run": run, "target": target, "mode": "recompute",
                         "prompt_tokens": target, "ttft_s": cold,
                         "text": "same" if run else "tie flipped", "valid": True})
    return rows


def test_summary_medians_parity_and_crossover() -> None:
    # restore = 0.6 s + 0.14 s/1k tokens, recompute = 0.16 s/1k tokens
    targets = {t: (0.6 + 0.14 * t / 1000, 0.16 * t / 1000) for t in (8000, 22000, 59000)}
    summary = summarize(rows_for(targets))
    e59 = summary["by_target"][59000]
    assert e59["restore_ttft"]["n"] == 3
    assert e59["restore_ttft"]["median"] == pytest.approx(targets[59000][0] + 0.01)
    assert e59["parity"] == "2/3"
    assert e59["dominant_stage"] == "file_read_s"
    assert summary["dominant_stage"] == "file_read_s"
    assert summary["suggested_fix"] == FIXES["file_read_s"]
    assert summary["crossover_tokens"] == pytest.approx(30_500, rel=0.05)
    assert summary["effective_restore_GBps"] == pytest.approx(131072 / 0.14e-3 / 1e9,
                                                              rel=0.01)
    assert "8000" in report({"summary": summary}) or "  8000" in report({"summary": summary})


def test_summary_ignores_invalid_rows() -> None:
    rows = rows_for({8000: (1.0, 1.2)}, runs=2)
    rows[0]["valid"] = False
    entry = summarize(rows)["by_target"][8000]
    assert entry["restore_ttft"]["n"] == 1 and entry["recompute_ttft"]["n"] == 2
