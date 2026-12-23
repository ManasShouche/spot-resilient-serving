"""Partial-layer evacuation with a hybrid (recompute + load) restore.

Idea: a CacheFlow-style restore (arXiv 2604.25080) recomputes the bottom
``k`` layers of a session's prefix while it loads the KV of the top
``n - k`` layers, so it never needs the bottom layers' KV. Under a spot
notice we therefore only have to evacuate the top ``n - k`` layers, which
roughly halves the bytes per session when load and recompute cost about
the same (our 8B / L40S measurements).

This module has three parts:

* a cost model (``best_split``, ``evac_bytes``) with linear per-layer costs;
* ``save_top_layers`` / ``hybrid_restore`` on a Hugging Face Llama-style
  model, which rebuild a full ``DynamicCache`` from recomputed bottom layers
  plus saved top layers;
* ``overlapped_restore``, which runs the recompute on the default CUDA
  stream while a side stream copies the saved layers to the GPU, so the two
  halves overlap (used by ``kvevac/hybrid_bench.py`` on a GPU).

The cost model ignores interference between the two halves and attention's
growing per-token cost; both are what the GPU benchmark measures.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Sequence


# ---------------------------------------------------------------- cost model


@dataclass(frozen=True)
class Split:
    recompute_layers: int  # k: bottom layers recomputed
    n_layers: int
    time_s: float  # predicted restore time, max(recompute, load)
    load_time_s: float
    recompute_time_s: float

    @property
    def saved_fraction(self) -> float:
        """Share of the session's KV that must have been evacuated."""
        return (self.n_layers - self.recompute_layers) / self.n_layers


def split_time(k: int, n_layers: int, load_all_s: float, recompute_all_s: float) -> Split:
    """Predicted restore time when the bottom ``k`` of ``n_layers`` are recomputed.

    ``load_all_s`` / ``recompute_all_s`` are the measured pure-load and
    pure-recompute times for the whole prefix. Costs are split evenly across
    layers (Llama layers are identical, so this is close for the GPU part).
    """
    if not 0 <= k <= n_layers:
        raise ValueError(f"k={k} outside [0, {n_layers}]")
    rec = recompute_all_s * k / n_layers
    load = load_all_s * (n_layers - k) / n_layers
    return Split(k, n_layers, max(rec, load), load, rec)


def best_split(n_layers: int, load_all_s: float, recompute_all_s: float) -> Split:
    """Split that minimises predicted restore time (ties -> fewer saved layers)."""
    best = None
    for k in range(n_layers + 1):
        s = split_time(k, n_layers, load_all_s, recompute_all_s)
        if best is None or s.time_s < best.time_s - 1e-12 or (
            abs(s.time_s - best.time_s) <= 1e-12 and k > best.recompute_layers
        ):
            best = s
    return best


def ideal_hybrid_time(load_all_s: float, recompute_all_s: float) -> float:
    """Continuous optimum L*R/(L+R): both halves finish together."""
    return load_all_s * recompute_all_s / (load_all_s + recompute_all_s)


def smallest_save_within(
    n_layers: int, load_all_s: float, recompute_all_s: float, slack: float = 0.15
) -> Split:
    """Fewest saved layers whose restore is within ``slack`` of the best split.

    This is the evacuation-side question: how little can we save and still
    restore (almost) as fast as if we had saved everything?
    """
    target = best_split(n_layers, load_all_s, recompute_all_s).time_s * (1 + slack)
    for k in range(n_layers, -1, -1):  # most recompute = least saved first
        s = split_time(k, n_layers, load_all_s, recompute_all_s)
        if s.time_s <= target:
            return s
    raise AssertionError("unreachable: k=best always qualifies")


def evac_bytes(tokens: int, bytes_per_token: int, saved_fraction: float) -> int:
    return int(round(tokens * bytes_per_token * saved_fraction))


def sessions_within_notice(
    session_tokens: Sequence[int],
    bytes_per_token: int,
    write_bw_bytes_s: float,
    notice_s: float,
    saved_fraction: float,
) -> int:
    """How many sessions (in the given order) fit in the notice at this save fraction."""
    budget = write_bw_bytes_s * notice_s
    used = 0
    n = 0
    for t in session_tokens:
        b = evac_bytes(t, bytes_per_token, saved_fraction)
        if used + b > budget:
            break
        used += b
        n += 1
    return n


# ------------------------------------------------------- model-side mechanics
# torch / transformers are imported lazily so the cost model stays usable in
# the simulator environment without them.


def _decoder(model):
    """The base decoder (``LlamaModel``) of a ``*ForCausalLM``."""
    return model.model if hasattr(model, "model") else model


def full_prefill(model, input_ids):
    """Prefill the whole prefix; returns (logits of last position, DynamicCache)."""
    import torch
    from transformers import DynamicCache

    cache = DynamicCache()
    with torch.no_grad():
        out = model(input_ids=input_ids, past_key_values=cache, use_cache=True, logits_to_keep=1)
    return out.logits[:, -1, :], out.past_key_values


def save_top_layers(cache, k: int):
    """KV tensors of layers ``k..n-1`` (what partial evacuation writes out)."""
    return [(layer.keys, layer.values) for layer in cache.layers[k:]]


def recompute_bottom(model, input_ids, k: int):
    """Run the prefix through only the bottom ``k`` decoder layers.

    Returns a DynamicCache holding those ``k`` layers. The final norm runs on
    the layer-``k`` hidden state and is discarded (cheap, one op).
    """
    import torch
    from transformers import DynamicCache

    cache = DynamicCache()
    if k == 0:
        return cache
    dec = _decoder(model)
    layers = dec.layers
    saved_n = dec.config.num_hidden_layers
    try:
        dec.layers = layers[:k]
        dec.config.num_hidden_layers = k
        with torch.no_grad():
            dec(input_ids=input_ids, past_key_values=cache, use_cache=True)
    finally:
        dec.layers = layers
        dec.config.num_hidden_layers = saved_n
    return cache


def assemble_cache(bottom_cache, top_kv):
    """Full cache = recomputed bottom layers followed by loaded top layers."""
    from transformers import DynamicCache

    cache = DynamicCache()
    i = 0
    for layer in bottom_cache.layers:
        cache.update(layer.keys, layer.values, i)
        i += 1
    for keys, values in top_kv:
        cache.update(keys, values, i)
        i += 1
    return cache


def hybrid_restore(model, input_ids, top_kv, k: int):
    """Rebuild the full prefix cache from the saved top layers (sequential, no overlap)."""
    n = _decoder(model).config.num_hidden_layers
    if len(top_kv) != n - k:
        raise ValueError(f"need {n - k} saved layers for k={k}, got {len(top_kv)}")
    return assemble_cache(recompute_bottom(model, input_ids, k), top_kv)


def overlapped_restore(model, input_ids, top_kv_host, k: int, device):
    """Hybrid restore with the H2D copy of saved layers on a side CUDA stream.

    ``top_kv_host``: list of (keys, values) CPU tensors, ideally pinned.
    Returns the assembled cache once both halves are done.
    """
    import torch

    copy_stream = torch.cuda.Stream(device=device)
    with torch.cuda.stream(copy_stream):
        top_dev = [
            (k_.to(device, non_blocking=True), v_.to(device, non_blocking=True))
            for k_, v_ in top_kv_host
        ]
    bottom = recompute_bottom(model, input_ids, k)  # default stream
    torch.cuda.current_stream(device).wait_stream(copy_stream)
    for kk, vv in top_dev:  # tell the allocator these are used on the main stream
        kk.record_stream(torch.cuda.current_stream(device))
        vv.record_stream(torch.cuda.current_stream(device))
    return assemble_cache(bottom, top_dev)


def greedy_continue(model, cache, next_ids, steps: int, start_pos: int):
    """Greedy-decode from a restored cache.

    ``next_ids`` (shape [1, m]) are the tokens after the cached prefix, e.g. the
    last prefix token or the new user turn; they are prefilled first, as a
    serving engine does after a cache hit. Returns (generated tokens, logits
    of every step).
    """
    import torch

    toks, logits_seen = [], []
    inp = next_ids
    pos = start_pos
    with torch.no_grad():
        for _ in range(steps):
            m = inp.shape[1]
            out = model(
                input_ids=inp,
                past_key_values=cache,
                use_cache=True,
                cache_position=torch.arange(pos, pos + m, device=inp.device),
                logits_to_keep=1,
            )
            pos += m
            last = out.logits[:, -1, :]
            logits_seen.append(last)
            inp = last.argmax(-1, keepdim=True)
            toks.append(int(inp))
    return toks, logits_seen
