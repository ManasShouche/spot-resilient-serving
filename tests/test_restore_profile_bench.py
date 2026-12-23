"""Baseline parsers and the fs-tier read replay (kvevac.vllm_plugin.restore_bench), and
the GPU driver's pure helpers (kvevac.vllm_plugin.restore_run)."""

import json

import pytest

from kvevac.vllm_plugin.restore_bench import (
    file_pattern_bench,
    parse_dd,
    parse_fio,
    parse_iperf3,
    read_files,
    write_chunk_files,
)
from kvevac.vllm_plugin.restore_profile import JsonlSink
from kvevac.vllm_plugin.restore_run import analyze, validity


def test_parse_dd() -> None:
    stderr = ("64+0 records in\n64+0 records out\n"
              "4294967296 bytes (4.3 GB, 4.0 GiB) copied, 3.2 s, 1.3 GB/s\n")
    assert parse_dd(stderr) == pytest.approx(4294967296 / 3.2)
    assert parse_dd("dd: failed to open") is None


def test_parse_fio_sums_jobs_and_skips_warnings() -> None:
    text = "fio: note: something\n" + json.dumps(
        {"jobs": [{"read": {"bw_bytes": 5e8}}, {"read": {"bw_bytes": 7e8}}]})
    assert parse_fio(text) == pytest.approx(1.2e9)
    assert parse_fio("not json") is None


def test_parse_iperf3() -> None:
    assert parse_iperf3(json.dumps({"end": {"sum_received": {"bits_per_second": 9.5e9}}})) \
        == 9.5e9
    assert parse_iperf3(json.dumps({"end": {"sum": {"bits_per_second": 1e9}}})) == 1e9
    assert parse_iperf3("{}") is None


def test_read_replay_reads_every_file_with_any_thread_count(tmp_path) -> None:
    chunk = 64 * 1024
    paths = write_chunk_files(tmp_path / "t", 9, chunk)
    for threads in (1, 4):
        result = read_files(paths, chunk, threads)
        assert result["files"] == 9 and not result["errors"]
        assert result["GBps"] > 0 and result["file_ms_p99"] >= result["file_ms_p50"]


def test_file_pattern_bench_cleans_up(tmp_path) -> None:
    out = file_pattern_bench(tmp_path / "files", chunk_bytes=32 * 1024, files=6,
                             threads=(1, 2), drop=lambda: False)
    assert [r["threads"] for r in out["runs"]] == [1, 2]
    assert all(r["files"] == 6 for r in out["runs"])
    assert not (tmp_path / "files").exists()


def test_validity_rules() -> None:
    assert validity("restore", None) == (False, "no profile record")
    assert validity("restore", {"read_keys": 0})[0] is False
    assert validity("restore", {"read_keys": 12}) == (True, "")
    assert validity("recompute", {"read_keys": 0, "load_keys": 0}) == (True, "")
    assert validity("recompute", {"read_keys": 0, "load_keys": 3})[0] is False


def test_analyze_joins_rows_to_profile_records_by_session(tmp_path) -> None:
    sink = JsonlSink(tmp_path / "p.jsonl")
    sink.write({"kind": "request", "session": "r0-t8000-restore", "t_new": 10.0,
                "t_lookup_first": 10.1, "t_promote_first": 10.2,
                "t_read_submit_first": 10.3, "t_read_done_last": 11.3, "read_jobs": 1,
                "read_keys": 500, "read_io_s": 0.9, "read_bytes": 10**9, "t_admit": 11.4,
                "load_keys": 500, "t_h2d_done": 11.5, "steps_at_new": 0, "steps_at_h2d": 9})
    sink.write({"kind": "request", "session": "r0-t8000-recompute", "t_new": 20.0,
                "read_keys": 0, "load_keys": 0})
    rows = [{"session": "r0-t8000-restore", "mode": "restore", "t_send": 9.9, "ttft_s": 2.0},
            {"session": "r0-t8000-recompute", "mode": "recompute", "t_send": 19.9,
             "ttft_s": 2.2},
            {"session": "lost", "mode": "restore", "t_send": 1.0, "ttft_s": 1.0}]
    analyze(rows, tmp_path / "p.jsonl")
    assert rows[0]["valid"] and rows[0]["breakdown"]["file_read_s"] == pytest.approx(1.0)
    assert rows[0]["breakdown"]["read_GBps"] == pytest.approx(1.0)
    assert rows[1]["valid"] and rows[1]["breakdown"]["file_read_s"] is None
    assert rows[2]["valid"] is False and rows[2]["breakdown"] is None


def test_driver_http_helpers_against_a_fake_server() -> None:
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    from kvevac.vllm_plugin import restore_run

    seen: list[dict] = []
    resets = iter([False, True])

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args) -> None:
            pass

        def do_POST(self) -> None:  # noqa: N802
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path.startswith("/reset_prefix_cache"):
                assert "reset_external=true" in self.path
                payload = json.dumps({"success": next(resets)}).encode()
            elif self.path == "/tokenize":
                payload = json.dumps({"count": 2040}).encode()
            else:
                seen.append(json.loads(body))
                chunks = [{"choices": [{"text": " a", "logprobs": {
                    "top_logprobs": [{" a": -0.1, " b": -2.0}]}}]},
                          {"choices": [{"text": " b"}]},
                          {"choices": [], "usage": {"prompt_tokens": 123}}]
                payload = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks).encode()
                payload += b"data: [DONE]\n\n"
            self.send_response(200)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    port = server.server_address[1]
    try:
        assert restore_run.reset_caches(port, tries=3) is True
        row = restore_run.complete(port, "m", "hello", "r0-t8000-recompute", 2,
                                   cache_salt="cold-x")
        assert row["text"] == " a b" and row["prompt_tokens"] == 123 and row["ttft_s"] > 0
        assert row["top_logprobs"] == [{" a": -0.1, " b": -2.0}]
        assert seen[0]["cache_salt"] == "cold-x"
        assert seen[0]["kv_transfer_params"] == {"kvevac_session_id": "r0-t8000-recompute"}
        restore_run.complete(port, "m", "hello", "r0-t8000-restore", 2)
        assert "cache_salt" not in seen[1]
        words = restore_run.turn1_words(port, "m", 8000, 32)
        assert words == int((8000 - 1500 * 1.02 - 32) / 1.02)
    finally:
        server.shutdown()
