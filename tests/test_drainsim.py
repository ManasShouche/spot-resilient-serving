from kvevac.drainsim import DrainConfig, Move, goodput, persistently_degraded, run, with_


def test_healthy_single_replica_stays_healthy():
    res = run(DrainConfig(replicas=1, rate_per_replica=0.015, duration_s=1800), seed=0)
    assert not persistently_degraded(res, 5)
    assert sum(res.completed) > 0


def test_burst_degrades_at_paper_like_load():
    base = DrainConfig(replicas=1, rate_per_replica=0.025)
    degraded = sum(persistently_degraded(run(with_(base, burst_at_s=900), s), 15)
                   for s in range(6))
    healthy_twins = sum(not persistently_degraded(run(base, s), 15) for s in range(6))
    assert degraded >= 3 and healthy_twins == 6


def test_drain_moves_kv_and_shares_arrivals():
    base = DrainConfig(replicas=3, rate_per_replica=0.02, drain_at_s=1200,
                       duration_s=2400, notice_s=30)
    none, moved = run(base, 1), run(with_(base, move=Move.RECENT), 1)
    assert none.moved_tokens == 0 and moved.moved_tokens > 0
    assert moved.rehomed_hits > 0 and none.rehomed_hits == 0
    assert sum(none.lookups[:20]) == sum(moved.lookups[:20])  # identical before drain


def test_budgeter_bounds_collapse():
    base = DrainConfig(replicas=3, rate_per_replica=0.035, drain_at_s=1800,
                       replacement_delay_s=900)
    res = run(with_(base, budgeter=True), 0)
    ref = run(with_(base, drain_at_s=None), 0)
    end = len(res.completed) - 1
    assert goodput(res, end - 10, end) >= 0.7 * goodput(ref, end - 10, end)
