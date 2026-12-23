"""GPU benchmark: partial-layer evacuation + overlapped hybrid restore.

For each split ``k`` (bottom ``k`` layers recomputed, top ``n - k`` loaded
from ``--store``), measures time-to-first-token of a 1-token continuation
after a restore, with the file reads + host-to-device copies running in
threads on a side CUDA stream while the bottom layers recompute.

    python -m kvevac.hybrid_bench --model NousResearch/Meta-Llama-3.1-8B-Instruct \
        --store /mnt/peer/hybrid --tokens 22000 59000 --repeats 5 --out hybrid.jsonl

``k = n`` is pure recompute, ``k = 0`` pure load (as the plugin does today,
minus vLLM's scheduler round trips). Each record has the split, saved
fraction, wall time and whether greedy output matched full recompute.
Run it on the same instance types as docs/phase3-results.md §2b so the
numbers line up with the 8.3 s / 9.1 s baseline. Not yet run on a GPU.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

from kvevac import hybrid_restore as hr


def _write_layers(store, cache, tag):
    import torch

    paths = []
    for i, layer in enumerate(cache.layers):
        pair = []
        for name, t in (("k", layer.keys), ("v", layer.values)):
            p = os.path.join(store, f"{tag}_L{i:03d}_{name}.bin")
            t.contiguous().view(torch.int16).cpu().numpy().tofile(p)
            pair.append((p, tuple(t.shape)))
        paths.append(pair)
    os.sync()
    return paths


def _drop_cache(path):
    fd = os.open(path, os.O_RDONLY)
    try:
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
    finally:
        os.close(fd)


def _stream_ctx(stream):
    import contextlib

    import torch

    return torch.cuda.stream(stream) if stream is not None else contextlib.nullcontext()


def _load_layer(pair, device, stream, dtype):
    import numpy as np
    import torch

    out = []
    for path, shape in pair:
        host = torch.from_numpy(np.fromfile(path, dtype=np.int16)).view(dtype).view(shape)
        if stream is not None:
            host = host.pin_memory()
        with _stream_ctx(stream):
            out.append(host.to(device, non_blocking=stream is not None))
    return tuple(out)


def _sync(device):
    import torch

    if device.type == "cuda":
        torch.cuda.synchronize(device)


def timed_restore(model, prefix, nxt, layer_files, k, device, threads):
    import torch

    n = model.config.num_hidden_layers
    stream = torch.cuda.Stream(device=device) if device.type == "cuda" else None
    dtype = next(model.parameters()).dtype
    _sync(device)
    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=threads) as pool:
        futs = [pool.submit(_load_layer, layer_files[i], device, stream, dtype) for i in range(k, n)]
        bottom = hr.recompute_bottom(model, prefix, k)
        t_rec = time.perf_counter()
        top = [f.result() for f in futs]
    t_read = time.perf_counter()
    if stream is not None:
        main_stream = torch.cuda.current_stream(device)
        main_stream.wait_stream(stream)
        for kk, vv in top:
            kk.record_stream(main_stream)
            vv.record_stream(main_stream)
    cache = hr.assemble_cache(bottom, top)
    toks, _ = hr.greedy_continue(model, cache, nxt, 1, prefix.shape[1])
    _sync(device)
    t1 = time.perf_counter()
    return t1 - t0, t_rec - t0, t_read - t0, cache, toks


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--model", default="NousResearch/Meta-Llama-3.1-8B-Instruct")
    ap.add_argument("--store", required=True, help="directory on the memory node (NFS)")
    ap.add_argument("--tokens", type=int, nargs="+", default=[22000, 59000])
    ap.add_argument("--splits", type=int, nargs="*", help="k values; default every 4th layer + ends")
    ap.add_argument("--repeats", type=int, default=5)
    ap.add_argument("--threads", type=int, default=16)
    ap.add_argument("--check-tokens", type=int, default=8)
    ap.add_argument("--out", default="hybrid.jsonl")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--dtype", default="bfloat16")
    ap.add_argument("--tiny", action="store_true", help="random 6-layer model, for a CPU smoke test")
    a = ap.parse_args(argv)

    import torch
    from transformers import AutoModelForCausalLM

    device = torch.device(a.device)
    dtype = getattr(torch, a.dtype)
    if a.tiny:
        from transformers import LlamaConfig, LlamaForCausalLM

        torch.manual_seed(0)
        cfg = LlamaConfig(vocab_size=130000, hidden_size=128, intermediate_size=256, num_hidden_layers=6,
                          num_attention_heads=8, num_key_value_heads=2, max_position_embeddings=200000)
        model = LlamaForCausalLM(cfg).to(dtype)
    else:
        model = AutoModelForCausalLM.from_pretrained(a.model, dtype=dtype)
    model = model.to(device).eval()
    n = model.config.num_hidden_layers
    splits = a.splits or sorted(set([0, n] + list(range(4, n, 4))))
    os.makedirs(a.store, exist_ok=True)
    g = torch.Generator().manual_seed(0)

    with open(a.out, "a") as out:
        for T in a.tokens:
            ids = torch.randint(1000, 120000, (1, T + 1), generator=g).to(device)
            prefix, nxt = ids[:, :-1], ids[:, -1:]
            _, ref = hr.full_prefill(model, prefix)
            files = _write_layers(a.store, ref, f"t{T}")
            ref_toks, _ = hr.greedy_continue(model, ref, nxt, a.check_tokens, T)
            del ref
            if device.type == "cuda":
                torch.cuda.empty_cache()
            for rep in range(a.repeats):
                for k in splits:
                    for pair in files:
                        for p, _ in pair:
                            _drop_cache(p)
                    wall, rec, read, cache, first_toks = timed_restore(model, prefix, nxt, files, k, device, a.threads)
                    match = None
                    if rep == 0:  # cache now holds prefix + nxt; continue from the first token
                        first = torch.tensor([[first_toks[0]]], device=device)
                        rest, _ = hr.greedy_continue(model, cache, first, a.check_tokens - 1, T + 1)
                        match = (first_toks + rest) == ref_toks
                    del cache
                    if device.type == "cuda":
                        torch.cuda.empty_cache()
                    rec_ = dict(tokens=T, k=k, n_layers=n, saved_fraction=(n - k) / n, rep=rep,
                                wall_s=wall, recompute_done_s=rec, reads_done_s=read, output_match=match)
                    out.write(json.dumps(rec_) + "\n")
                    out.flush()
                    print(rec_, flush=True)


if __name__ == "__main__":
    main()
