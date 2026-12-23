"""Baselines for the restore profile, measured on the same two nodes (no vLLM running).

- NFS sequential read (and write) of the mounted tier: dd with O_DIRECT, fio if present
  (1 and 8 jobs), and a Python replay of vLLM's fs-tier read pattern: one file per
  chunk (default 2 MiB), opened, read with O_DIRECT and closed, by 1, 4 and 16 threads.
  The 1-thread number is what upstream's promotion path gets (one pool task per job).
- Network: iperf3 against the memory node (1 and 8 streams), else a Python socket
  stream to a sink on port 5202 of the memory node.
- Host->GPU copy with torch: one pinned buffer, one pageable buffer, and many
  chunk-sized copies from pinned memory (the shape of a block-wise restore).

    python -m kvevac.vllm_plugin.restore_bench --tier-dir /mnt/peer/rp-bench \\
        --peer 10.0.0.12 --out baseline.json [--network-only] [--skip-h2d]

Every measurement is best-effort: a failure is recorded in the JSON, not raised.
"""

from __future__ import annotations

import argparse
import json
import mmap
import os
import re
import shutil
import socket
import statistics
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

O_DIRECT = getattr(os, "O_DIRECT", 0)
SINK_PORT = 5202


# ------------------------------------------------------------------------ parsers
_DD = re.compile(r"(\d+) bytes .*copied, ([\d.]+) s")


def parse_dd(stderr: str) -> float | None:
    """Bytes/s from dd's summary line ("... bytes (...) copied, 1.23 s, ...")."""
    match = _DD.search(stderr)
    if not match or float(match.group(2)) <= 0:
        return None
    return int(match.group(1)) / float(match.group(2))


def parse_fio(text: str, rw: str = "read") -> float | None:
    """Total bytes/s over all jobs of fio's --output-format=json."""
    try:
        jobs = json.loads(text[text.index("{"):])["jobs"]
    except (ValueError, KeyError):
        return None
    total = sum(float(job.get(rw, {}).get("bw_bytes", 0)) for job in jobs)
    return total or None


def parse_iperf3(text: str) -> float | None:
    """Received bits/s from iperf3 -J."""
    try:
        end = json.loads(text)["end"]
    except (ValueError, KeyError):
        return None
    for key in ("sum_received", "sum"):
        if key in end and "bits_per_second" in end[key]:
            return float(end[key]["bits_per_second"])
    return None


# ------------------------------------------------------------------------ helpers
def drop_caches() -> bool:
    """Empty the page cache so reads go to the network (needs root)."""
    try:
        os.sync()
        Path("/proc/sys/vm/drop_caches").write_text("3\n")
        return True
    except OSError:
        return False


def _run(cmd: list[str], timeout: float = 300) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _aligned(nbytes: int) -> mmap.mmap:
    """Page-aligned buffer (O_DIRECT needs aligned memory)."""
    return mmap.mmap(-1, nbytes)


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))]


# --------------------------------------------------------------------- NFS reads
def dd_bench(tier_dir: Path, gb: float = 4.0, read_bs: str = "2M") -> dict:
    """Sequential write (64 MiB blocks) then read of one file, both O_DIRECT."""
    tier_dir.mkdir(parents=True, exist_ok=True)
    target = tier_dir / "dd.test"
    count = max(1, int(gb * 16))
    out: dict = {"file_GB": round(count * 64 * 2**20 / 1e9, 2)}
    try:
        w = _run(["dd", "if=/dev/zero", f"of={target}", "bs=64M", f"count={count}",
                  "oflag=direct"])
        out["write_GBps"] = round((parse_dd(w.stderr) or 0) / 1e9, 3) or None
        for bs in (read_bs, "64M"):
            out["page_cache_dropped"] = drop_caches()
            r = _run(["dd", f"if={target}", "of=/dev/null", f"bs={bs}", "iflag=direct"])
            out[f"read_GBps_bs{bs}"] = round((parse_dd(r.stderr) or 0) / 1e9, 3) or None
    except (OSError, subprocess.SubprocessError) as exc:
        out["error"] = repr(exc)
    finally:
        target.unlink(missing_ok=True)
    return out


def fio_bench(tier_dir: Path, size_gb: float = 2.0, bs: str = "2M",
              jobs: tuple[int, ...] = (1, 8)) -> dict:
    if not shutil.which("fio"):
        return {"skipped": "fio not installed"}
    tier_dir.mkdir(parents=True, exist_ok=True)
    out: dict = {"bs": bs}
    for n in jobs:
        drop_caches()
        try:
            r = _run(["fio", "--name=rp", f"--directory={tier_dir}", "--rw=read",
                      f"--bs={bs}", "--direct=1", "--ioengine=psync", f"--numjobs={n}",
                      f"--size={max(1, int(size_gb * 1024 / n))}M", "--group_reporting",
                      "--output-format=json"], timeout=600)
            bw = parse_fio(r.stdout)
            out[f"read_GBps_jobs{n}"] = round(bw / 1e9, 3) if bw else None
        except (OSError, subprocess.SubprocessError) as exc:
            out[f"error_jobs{n}"] = repr(exc)
    for path in tier_dir.glob("rp.*"):
        path.unlink(missing_ok=True)
    return out


def _open_flags(direct: bool) -> int:
    return os.O_RDONLY | (O_DIRECT if direct else 0)


def write_chunk_files(tier_dir: Path, files: int, chunk_bytes: int) -> list[Path]:
    tier_dir.mkdir(parents=True, exist_ok=True)
    block = os.urandom(min(chunk_bytes, 1 << 20))
    data = (block * (chunk_bytes // len(block) + 1))[:chunk_bytes]
    paths = []
    for i in range(files):
        path = tier_dir / f"chunk-{i:05d}.bin"
        path.write_bytes(data)
        paths.append(path)
    return paths


def read_files(paths: list[Path], chunk_bytes: int, threads: int, *,
               direct: bool = True) -> dict:
    """Read every file once, like vLLM's fs tier (open, readv into a CPU slot, close),
    with `threads` workers each taking every threads-th file."""
    latencies: list[float] = []
    lock = threading.Lock()
    errors: list[str] = []
    used_direct = [direct and bool(O_DIRECT)]

    def worker(index: int) -> None:
        buf = _aligned(chunk_bytes)
        mine = []
        try:
            for path in paths[index::threads]:
                start = time.perf_counter()
                try:
                    fd = os.open(path, _open_flags(used_direct[0]))
                except OSError:  # no O_DIRECT here (e.g. tmpfs): buffered, as vLLM does
                    used_direct[0] = False
                    fd = os.open(path, _open_flags(False))
                try:
                    got = os.readv(fd, [buf])
                finally:
                    os.close(fd)
                if got != chunk_bytes:
                    raise OSError(f"short read {got} of {chunk_bytes} from {path}")
                mine.append(time.perf_counter() - start)
        except OSError as exc:
            with lock:
                errors.append(repr(exc))
        finally:
            buf.close()
        with lock:
            latencies.extend(mine)

    started = time.perf_counter()
    pool = [threading.Thread(target=worker, args=(i,)) for i in range(threads)]
    for t in pool:
        t.start()
    for t in pool:
        t.join()
    elapsed = time.perf_counter() - started
    total = len(latencies) * chunk_bytes
    return {"threads": threads, "files": len(latencies), "s": round(elapsed, 4),
            "GBps": round(total / elapsed / 1e9, 3) if elapsed > 0 else None,
            "file_ms_p50": round(1e3 * (_pct(latencies, 0.5) or 0), 3),
            "file_ms_p99": round(1e3 * (_pct(latencies, 0.99) or 0), 3),
            "o_direct": used_direct[0], "errors": errors[:3]}


def file_pattern_bench(tier_dir: Path, *, chunk_bytes: int = 2 << 20, files: int = 512,
                       threads: tuple[int, ...] = (1, 4, 16),
                       drop: Callable[[], bool] = drop_caches) -> dict:
    out: dict = {"chunk_bytes": chunk_bytes, "files": files, "runs": []}
    try:
        paths = write_chunk_files(tier_dir, files, chunk_bytes)
        for n in threads:
            dropped = drop()
            out["runs"].append({**read_files(paths, chunk_bytes, n), "dropped": dropped})
    except OSError as exc:
        out["error"] = repr(exc)
    finally:
        shutil.rmtree(tier_dir, ignore_errors=True)
    return out


# ------------------------------------------------------------------------ network
def iperf3_bench(peer: str, seconds: int = 8, streams: tuple[int, ...] = (1, 8)) -> dict:
    if not shutil.which("iperf3"):
        return {"skipped": "iperf3 not installed"}
    out: dict = {}
    for n in streams:
        for label, extra in (("to_peer", []), ("from_peer", ["-R"])):
            try:
                r = _run(["iperf3", "-c", peer, "-J", "-t", str(seconds), "-P", str(n),
                          *extra], timeout=seconds + 30)
                bps = parse_iperf3(r.stdout)
                out[f"{label}_Gbps_P{n}"] = round(bps / 1e9, 2) if bps else None
            except (OSError, subprocess.SubprocessError) as exc:
                out[f"{label}_error_P{n}"] = repr(exc)
    return out


def socket_bench(peer: str, seconds: float = 8.0, port: int = SINK_PORT) -> dict:
    """Send zeros to the memory node's sink for `seconds`; sender-side Gbit/s."""
    buf = bytes(4 << 20)
    sent = 0
    try:
        with socket.create_connection((peer, port), timeout=10) as sock:
            start = time.perf_counter()
            while time.perf_counter() - start < seconds:
                sock.sendall(buf)
                sent += len(buf)
            elapsed = time.perf_counter() - start
    except OSError as exc:
        return {"error": repr(exc)}
    return {"Gbps": round(sent * 8 / elapsed / 1e9, 2), "bytes": sent}


def network_bench(peer: str | None) -> dict:
    if not peer:
        return {"skipped": "no peer"}
    out = {"iperf3": iperf3_bench(peer)}
    if not any(k.endswith("P1") and v for k, v in out["iperf3"].items()):
        out["socket"] = socket_bench(peer)
    return out


# ---------------------------------------------------------------------------- H2D
def h2d_bench(total_bytes: int = 1 << 30, chunk_bytes: int = 2 << 20) -> dict:
    try:
        import torch
    except ImportError:
        return {"skipped": "no torch"}
    if not torch.cuda.is_available():
        return {"skipped": "no CUDA"}
    dev = torch.device("cuda")
    gpu = torch.empty(total_bytes, dtype=torch.uint8, device=dev)
    out: dict = {"bytes": total_bytes}

    def timed(fn: Callable[[], None], repeats: int = 3) -> float:
        times = []
        for _ in range(repeats):
            start, end = torch.cuda.Event(enable_timing=True), torch.cuda.Event(
                enable_timing=True)
            torch.cuda.synchronize()
            start.record()
            fn()
            end.record()
            end.synchronize()
            times.append(start.elapsed_time(end) / 1e3)
        return statistics.median(times)

    pinned = torch.empty(total_bytes, dtype=torch.uint8, pin_memory=True)
    pageable = torch.empty(total_bytes, dtype=torch.uint8)
    out["pinned_GBps"] = round(total_bytes / timed(
        lambda: gpu.copy_(pinned, non_blocking=True)) / 1e9, 2)
    out["pageable_GBps"] = round(total_bytes / timed(lambda: gpu.copy_(pageable)) / 1e9, 2)
    n = total_bytes // chunk_bytes

    def chunked() -> None:
        for i in range(n):
            gpu[i * chunk_bytes:(i + 1) * chunk_bytes].copy_(
                pinned[i * chunk_bytes:(i + 1) * chunk_bytes], non_blocking=True)

    out["pinned_chunked_GBps"] = round(n * chunk_bytes / timed(chunked) / 1e9, 2)
    out["chunk_bytes"] = chunk_bytes
    out["gpu"] = torch.cuda.get_device_name(0)
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--tier-dir", type=Path, help="scratch dir on the NFS tier")
    parser.add_argument("--peer", help="memory node IP (iperf3 server / socket sink)")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--gb", type=float, default=4.0, help="dd file size")
    parser.add_argument("--chunk-mb", type=float, default=2.0)
    parser.add_argument("--files", type=int, default=512)
    parser.add_argument("--network-only", action="store_true")
    parser.add_argument("--skip-h2d", action="store_true")
    args = parser.parse_args()
    result: dict = {"started_unix": time.time()}

    def save() -> None:
        args.out.write_text(json.dumps(result, indent=1))

    result["network"] = network_bench(args.peer)
    save()
    if not args.network_only and args.tier_dir:
        result["dd"] = dd_bench(args.tier_dir, args.gb)
        save()
        result["fio"] = fio_bench(args.tier_dir)
        save()
        result["files"] = file_pattern_bench(args.tier_dir / "files",
                                             chunk_bytes=int(args.chunk_mb * 2**20),
                                             files=args.files)
        save()
        shutil.rmtree(args.tier_dir, ignore_errors=True)
    if not args.network_only and not args.skip_h2d:
        try:
            result["h2d"] = h2d_bench(chunk_bytes=int(args.chunk_mb * 2**20))
        except Exception as exc:  # recorded, not fatal (OOM, driver)  # noqa: BLE001
            result["h2d"] = {"error": repr(exc)}
    result["finished_unix"] = time.time()
    save()
    print(json.dumps(result)[:2000])


if __name__ == "__main__":
    main()
