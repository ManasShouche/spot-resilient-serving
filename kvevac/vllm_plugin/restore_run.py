"""Restore vs recompute, with a per-stage breakdown of the restore (one GPU node).

One vLLM server in deferred mode, loaded through the profiled spec
(kvevac.vllm_plugin.profiled) with KVEVAC_RESTORE_PROFILE set, its secondary tier on
the memory node's NFS export:

1. For each target length (default 8k, 22k, 40k and 59k turn-2 tokens), serve turn 1
   of one session and flush that session's KV to the tier with the plugin's deadline
   flush (one session at a time, so each fits the CPU tier before it is shipped).
2. For run in 1..N, for each length, in alternating order: reset the GPU prefix cache
   and the CPU tier (POST /reset_prefix_cache?reset_external=true, dev mode), drop the
   page cache, then send turn 2 either as is ("restore": the prefix exists only on the
   tier) or with a fresh cache_salt ("recompute": no block hash matches, full prefill).
   Deferred mode keeps the recompute runs' KV off the tier.
3. Join each request with its profile record (by kvevac_session_id), check that the
   restore really read from the tier and the recompute did not, compare greedy outputs,
   and write restore-profile.json (rows, breakdowns, summary).

    python -m kvevac.vllm_plugin.restore_run --model M --tier /mnt/peer/kvevac-tier \\
        --out results --logs /opt/kvevac --runs 5 --targets 8000,22000,40000,59000
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from kvevac.vllm_plugin.core import FlushRequest, write_flush_request
from kvevac.vllm_plugin.gpu_test import SHM, Server, log, text, tier_stats
from kvevac.vllm_plugin.restore_bench import drop_caches
from kvevac.vllm_plugin.restore_profile import (
    ENV_VAR,
    breakdown,
    load_profile,
    run_schedule,
    summarize,
)

PORT = 8011
SUFFIX_WORDS = 1_500  # as in gpu_test (turn 2 = turn 1 + its output + this)
OUTPUT_TOKENS = 32
TOKENS_PER_WORD = 1.02  # Llama-3 on gpu_test's vocabulary; refined with /tokenize


class ProfiledServer(Server):
    """gpu_test's Server (health wait, SIGKILL cleanup), loading the plugin through the
    profiled spec module, in deferred mode with the given control file."""

    def __init__(self, port: int, args: argparse.Namespace, tier: Path, control: Path,
                 tier_bps: float) -> None:
        cfg = {
            "kv_connector": "OffloadingConnector", "kv_role": "kv_both",
            "kv_connector_extra_config": {
                "spec_name": "DeadlineTieringOffloadingSpec",
                "spec_module_path": "kvevac.vllm_plugin.profiled",
                "cpu_bytes_to_use": int(args.cpu_gb * 2**30),
                "secondary_tiers": [{"type": "fs", "root_dir": str(tier)}],
                "kvevac": {"cascade_mode": "deferred", "tier_bytes_per_s": tier_bps,
                           "control_path": str(control)},
            },
        }
        cmd = [args.python, "-m", "vllm.entrypoints.openai.api_server", "--model",
               args.model, "--port", str(port), "--max-model-len", str(args.max_model_len),
               "--gpu-memory-utilization", str(args.gpu_util),
               "--kv-transfer-config", json.dumps(cfg)]
        env = {**os.environ, "PYTHONHASHSEED": "0", "VLLM_USE_FLASHINFER_SAMPLER": "0"}
        self.name, self.port = "P", port
        self.log_path = Path(args.logs) / "vllm-P.log"
        log(f"starting P (deferred, profiled) on :{port}")
        self.shm_before = set(os.listdir(SHM)) if os.path.isdir(SHM) else set()
        self.proc = subprocess.Popen(cmd, env=env, stdout=self.log_path.open("w"),
                                     stderr=subprocess.STDOUT, start_new_session=True)
        self.wait_healthy()


def post(port: int, path: str, body: dict | None = None, timeout: float = 30.0) -> dict:
    data = json.dumps(body).encode() if body is not None else b""
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data,
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        raw = resp.read()
    return json.loads(raw) if raw else {}


def count_tokens(port: int, model: str, prompt: str) -> int | None:
    try:
        return int(post(port, "/tokenize", {"model": model, "prompt": prompt})["count"])
    except (OSError, ValueError, KeyError):
        return None


def reset_caches(port: int, tries: int = 30) -> bool:
    """Empty the GPU prefix cache and the CPU tier; the NFS tier keeps its files."""
    for _ in range(tries):
        try:
            if post(port, "/reset_prefix_cache?reset_external=true").get("success", True):
                return True
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise RuntimeError("no /reset_prefix_cache: set VLLM_SERVER_DEV_MODE=1") \
                    from exc
        except (OSError, ValueError):
            pass
        time.sleep(1)  # blocks still held by a finishing request or store job
    return False


def complete(port: int, model: str, prompt: str, session: str, max_tokens: int, *,
             cache_salt: str | None = None, timeout_s: float = 900.0) -> dict:
    """Streaming greedy completion; wall-clock send time, TTFT, text, top-2 logprobs."""
    body = {"model": model, "prompt": prompt, "max_tokens": max_tokens, "temperature": 0,
            "stream": True, "stream_options": {"include_usage": True}, "logprobs": 2,
            "kv_transfer_params": {"kvevac_session_id": session}}
    if cache_salt:
        body["cache_salt"] = cache_salt
    req = urllib.request.Request(f"http://127.0.0.1:{port}/v1/completions",
                                 data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"})
    t_send, sent = time.time(), time.perf_counter()
    ttft, out, usage, top = None, [], {}, []
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        for raw in resp:
            line = raw.decode().strip()
            if not line.startswith("data:") or line[5:].strip() == "[DONE]":
                continue
            chunk = json.loads(line[5:])
            usage = chunk.get("usage") or usage
            for choice in chunk.get("choices", []):
                if choice.get("text"):
                    ttft = ttft or time.perf_counter() - sent
                    out.append(choice["text"])
                    for alts in (choice.get("logprobs") or {}).get("top_logprobs") or []:
                        top.append({k: round(v, 4) for k, v in (alts or {}).items()})
    return {"session": session, "t_send": t_send, "ttft_s": round(ttft or -1, 4),
            "text": "".join(out), "top_logprobs": top[:8],
            "prompt_tokens": usage.get("prompt_tokens"),
            "total_s": round(time.perf_counter() - sent, 4)}


def flush_session(port: int, model: str, control: Path, seq: int, sid: str,
                  timeout_s: float = 120.0) -> dict | None:
    """Ship one session's KV to the tier with the plugin's deadline flush."""
    deadline = time.time() + timeout_s
    write_flush_request(control, FlushRequest(seq=seq, deadline_unix=deadline, only=[sid]))
    status = control.with_suffix(control.suffix + ".status")
    started = time.time()
    while time.time() < deadline:
        complete(port, model, "wake", f"wake-{seq}", 1)  # make the scheduler step
        try:
            report = json.loads(status.read_text())
        except (OSError, ValueError):
            report = None
        if report and report.get("seq") == seq and report.get("finished_unix"):
            report["wall_s"] = round(time.time() - started, 2)
            return report
        time.sleep(0.5)
    return None


def turn1_words(port: int, model: str, target: int, output_tokens: int) -> int:
    """Words of turn 1 so that turn 2 (turn 1 + output + suffix) is about `target`."""
    sample = text("calibrate", 2000)
    counted = count_tokens(port, model, sample)
    per_word = counted / 2000 if counted else TOKENS_PER_WORD
    suffix_tokens = SUFFIX_WORDS * per_word
    return max(500, int((target - suffix_tokens - output_tokens) / per_word))


def validity(mode: str, bd: dict | None) -> tuple[bool, str]:
    """A restore must have read its prefix from the tier; a recompute must not have
    loaded anything (else the cache reset or the salt did not work)."""
    if bd is None:
        return False, "no profile record"
    if mode == "restore":
        if not bd.get("read_keys"):
            return False, "restore read nothing from the tier"
        return True, ""
    if bd.get("read_keys") or bd.get("load_keys"):
        return False, "recompute loaded KV"
    return True, ""


def analyze(rows: list[dict], profile: Path) -> list[dict]:
    requests, h2d, _ = load_profile(profile)
    by_session = {r.get("session"): r for r in requests}
    for row in rows:
        record = by_session.get(row["session"])
        row["breakdown"] = breakdown(record, row, h2d) if record else None
        row["valid"], row["invalid_reason"] = validity(row["mode"], row["breakdown"])
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", required=True)
    parser.add_argument("--tier", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--logs", type=Path, default=Path("."))
    parser.add_argument("--python", default=sys.executable)
    parser.add_argument("--cpu-gb", type=float, default=14.0)
    parser.add_argument("--gpu-util", type=float, default=0.85)
    parser.add_argument("--max-model-len", type=int, default=98_304)
    parser.add_argument("--targets", default="8000,22000,40000,59000")
    parser.add_argument("--runs", type=int, default=5)
    parser.add_argument("--tier-bps", type=float, default=1.3e9,
                        help="tier write rate for the flush planner (measured 8 Oct)")
    parser.add_argument("--deadline-unix", type=float, default=0.0,
                        help="stop starting new measurements after this time")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    args.tier.mkdir(parents=True, exist_ok=True)
    targets = [int(t) for t in args.targets.split(",") if t]
    profile = args.out / "restore-profile.jsonl"
    profile.unlink(missing_ok=True)
    os.environ[ENV_VAR] = str(profile)
    os.environ["VLLM_SERVER_DEV_MODE"] = "1"  # /reset_prefix_cache
    control = args.out / "flush.json"
    result: dict = {"model": args.model, "targets": targets, "runs": args.runs,
                    "tier": str(args.tier), "cpu_gb": args.cpu_gb, "rows": [],
                    "turn1": {}, "flush": {}}
    report_path = args.out / "restore-profile.json"

    def save() -> None:
        report_path.write_text(json.dumps(result, indent=1))

    server = ProfiledServer(PORT, args, args.tier, control, args.tier_bps)
    try:
        prompts: dict[int, str] = {}
        for seq, target in enumerate(targets, start=1):
            sid = f"t{target}"
            words = turn1_words(PORT, args.model, target, OUTPUT_TOKENS)
            turn1 = text(sid, words)
            first = complete(PORT, args.model, turn1, sid, OUTPUT_TOKENS)
            time.sleep(3)  # let GPU->CPU stores land
            report = flush_session(PORT, args.model, control, seq, sid)
            result["turn1"][target] = {k: first[k] for k in ("ttft_s", "prompt_tokens")}
            result["flush"][target] = report
            prompts[target] = turn1 + first["text"] + " " + text(sid + "-turn2", SUFFIX_WORDS)
            log(f"{sid}: turn 1 {first['prompt_tokens']} tokens; flushed "
                f"{(report or {}).get('keys_confirmed')} blocks in "
                f"{(report or {}).get('wall_s')} s")
            save()
        result["tier_after_populate"] = tier_stats(args.tier)
        save()

        for run, target, order in run_schedule(targets, args.runs):
            if args.deadline_unix and time.time() > args.deadline_unix:
                result["stopped_early"] = f"deadline before run {run} target {target}"
                log(result["stopped_early"])
                break
            for mode in order:
                if not reset_caches(PORT):
                    log("cache reset failed; measuring anyway (validity check will flag it)")
                dropped = drop_caches()
                salt = f"cold-{run}-{target}-{uuid.uuid4().hex[:8]}" \
                    if mode == "recompute" else None
                row = complete(PORT, args.model, prompts[target],
                               f"r{run}-t{target}-{mode}", OUTPUT_TOKENS, cache_salt=salt)
                row.update(run=run, target=target, mode=mode, page_cache_dropped=dropped)
                result["rows"].append(row)
                log(f"run {run} {target} {mode}: {row['prompt_tokens']} tokens, "
                    f"TTFT {row['ttft_s']} s")
                save()
    finally:
        server.kill()
        time.sleep(2)  # let the last profile lines land
        analyze(result["rows"], profile)
        result["summary"] = summarize(result["rows"])
        _, _, workers = load_profile(profile)
        result["workers"] = workers
        save()
    log(f"summary: {json.dumps(result['summary'])[:600]}")


if __name__ == "__main__":
    main()
