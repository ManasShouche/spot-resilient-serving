import pytest

from kvevac import hybrid_restore as hr


def test_best_split_balances_halves():
    # Our 8B / L40S 59k-token turn: load 8.3 s, recompute 9.1 s.
    s = hr.best_split(32, 8.3, 9.1)
    assert abs(s.time_s - hr.ideal_hybrid_time(8.3, 9.1)) < 0.2
    assert 0.4 < s.saved_fraction < 0.6
    assert 8.3 / s.time_s > 1.8


def test_split_extremes_are_pure_strategies():
    assert hr.split_time(0, 32, 8.3, 9.1).time_s == pytest.approx(8.3)
    assert hr.split_time(32, 32, 8.3, 9.1).time_s == pytest.approx(9.1)
    assert hr.split_time(32, 32, 8.3, 9.1).saved_fraction == 0.0


def test_lopsided_costs_give_small_gain():
    # Load 3.25x faster than recompute (like the 24B / L4 run): gain ~1.3x.
    s = hr.best_split(40, 1.0, 3.25)
    assert 1.2 < 1.0 / s.time_s < 1.35
    assert s.saved_fraction > 0.7


def test_smallest_save_within_slack_saves_less():
    best = hr.best_split(32, 8.3, 9.1)
    lean = hr.smallest_save_within(32, 8.3, 9.1, slack=0.15)
    assert lean.saved_fraction <= best.saved_fraction
    assert lean.time_s <= best.time_s * 1.15 + 1e-9


def test_sessions_within_notice_doubles_at_half_save():
    sessions = [40_000] * 20
    bpt = 128 * 1024
    full = hr.sessions_within_notice(sessions, bpt, 1.5e9, 30, 1.0)
    half = hr.sessions_within_notice(sessions, bpt, 1.5e9, 30, 0.5)
    assert half >= 2 * full - 1 and full >= 1


torch = pytest.importorskip("torch")
transformers = pytest.importorskip("transformers")


@pytest.fixture(scope="module")
def tiny_llama():
    torch.manual_seed(0)
    cfg = transformers.LlamaConfig(
        vocab_size=512,
        hidden_size=128,
        intermediate_size=256,
        num_hidden_layers=6,
        num_attention_heads=8,
        num_key_value_heads=2,  # GQA, like Llama-3.1-8B
        max_position_embeddings=1024,
    )
    model = transformers.LlamaForCausalLM(cfg).eval().to(torch.float32)
    return model


@pytest.mark.parametrize("k", [0, 1, 3, 5, 6])
def test_hybrid_restore_matches_full_recompute(tiny_llama, k):
    model = tiny_llama
    torch.manual_seed(1)
    ids = torch.randint(0, 512, (1, 200))
    prefix, nxt = ids[:, :-1], ids[:, -1:]

    # Reference: cold full recompute of the prefix, then decode.
    _, ref_cache = hr.full_prefill(model, prefix)
    top = [(kk.clone(), vv.clone()) for kk, vv in hr.save_top_layers(ref_cache, k)]
    ref_toks, ref_logits = hr.greedy_continue(model, ref_cache, nxt, 12, prefix.shape[1])

    # Hybrid: only layers k..n-1 were evacuated; bottom k are recomputed.
    cache = hr.hybrid_restore(model, prefix, top, k)
    assert len(cache.layers) == model.config.num_hidden_layers
    toks, logits = hr.greedy_continue(model, cache, nxt, 12, prefix.shape[1])

    assert toks == ref_toks
    for a, b in zip(logits, ref_logits):
        assert torch.allclose(a, b, atol=1e-5, rtol=1e-5)


def test_hybrid_restore_rejects_wrong_layer_count(tiny_llama):
    ids = torch.randint(0, 512, (1, 20))
    _, cache = hr.full_prefill(tiny_llama, ids)
    with pytest.raises(ValueError):
        hr.hybrid_restore(tiny_llama, ids, hr.save_top_layers(cache, 2), 3)


def test_recompute_bottom_leaves_model_intact(tiny_llama):
    n = tiny_llama.config.num_hidden_layers
    hr.recompute_bottom(tiny_llama, torch.randint(0, 512, (1, 10)), 2)
    assert tiny_llama.config.num_hidden_layers == n
    assert len(tiny_llama.model.layers) == n
