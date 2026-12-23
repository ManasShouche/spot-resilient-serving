"""Closed-loop prefix-cache simulator for drain-induced metastability.

Separate from `kvevac.sim` on purpose: that simulator replays sessions at trace times on
a large fleet and has no closed loop, so it cannot show a backlog that feeds itself.
Its results are unchanged by this module.

Question: when one replica of a small fleet drains (spot reclaim) and a cold
replacement joins later, does losing the drained replica's idle-session KV push the
survivors into the persistent degraded regime described in arXiv 2611.13412, and how
much of that KV must be moved to prevent it?

Model (one replica):
- Sessions arrive as a Poisson process and are routed once (sticky). Each session is a
  closed loop of T turns: turn k+1 is issued Z ~ Exp(mean_think_s) after turn k's
  response. Context starts at `base_tokens` and grows by `tool_tokens + output_tokens`
  per turn.
- The GPU is one FCFS work server. A turn costs `prefill_s(new tokens) + decode_gpu_s`
  of server time, then `decode_wall_s` of latency that does not occupy the server
  (decode is batched). A hit prefills only the tokens added since the last turn; a
  miss prefills the whole context.
- The KV pool holds `pool_tokens`. A session's context is resident from admission of a
  turn until evicted; running turns are pinned; idle sessions are evicted LRU when a
  turn needs room.
- Calibrated against the paper's Qwen3-8B / MI300X numbers (see `PaperCalibration`).
  This is a fluid caricature of continuous batching. It is meant to reproduce the
  *qualitative* regime and its load threshold, not latencies.

Fleet: R replicas, least-sessions routing at session arrival. A drain sends a notice
at `drain_at_s`; the replica stops taking new sessions, its running turns finish, and
at `drain_at_s + notice_s` it is gone. Its sessions continue on survivors. Before it
goes, a policy may move some idle sessions' KV into the survivor each session will be
routed to. A cold replacement joins `replacement_delay_s` after the drain.

Admission control (`budgeter=True`) follows the paper's gateway budgeter: track
D = sum of resident demand of admitted sessions; admit while D <= 0.75 C; park a
session at a turn boundary when D > 0.95 C; re-admit parked sessions first.
"""

from __future__ import annotations

import heapq
import itertools
import random
import statistics
from collections import OrderedDict, deque
from dataclasses import dataclass, field, replace
from enum import StrEnum


@dataclass(frozen=True)
class PaperCalibration:
    """Workload and cost model from arXiv 2611.13412 (Qwen3-8B, vLLM, one MI300X).

    c(L) = -0.06 s + 0.146 ms x L was fitted there on cache-disabled runs. We add a fixed
    per-turn decode share so that cache-warm capacity is about 0.05 sessions/s, the
    value the paper reports. Pool = 400K tokens.
    """

    pool_tokens: int = 400_000
    base_tokens: int = 6_000
    tool_tokens: int = 1_000
    output_tokens: int = 300
    turns: int = 25
    mean_think_s: float = 5.0
    prefill_intercept_s: float = -0.06
    prefill_per_token_s: float = 0.146e-3
    min_prefill_s: float = 0.02
    decode_gpu_s: float = 0.62
    decode_wall_s: float = 6.0


class Move(StrEnum):
    NONE = "none"
    RECENT = "recent"
    """Most recently active idle sessions first (the Mooncake RFC / SGLang proposal)."""
    FIT = "fit"
    """Most recent first, but only into free space: never evict a survivor's sessions."""


@dataclass(frozen=True)
class DrainConfig:
    replicas: int = 1
    rate_per_replica: float = 0.035
    """Session arrivals per second per replica (paper's paired runs: 0.035)."""
    duration_s: float = 90 * 60
    burst_at_s: float | None = None
    burst_len_s: float = 300.0
    burst_extra: float = 1.5
    """Extra arrival rate during the burst, as a multiple of the base rate."""
    drain_at_s: float | None = None
    notice_s: float = 120.0
    replacement_delay_s: float = 300.0
    move: Move = Move.NONE
    move_fraction: float = 1.0
    """Upper bound on the fraction of the drained replica's idle KV to move."""
    move_bytes_per_s: float = 1.5e9
    kv_bytes_per_token: int = 144 * 1024
    moved_as_recent: bool = False
    """Insert moved KV as most recently used on the survivor (default: least recent,
    since it has not been used there yet)."""
    budgeter: bool = False
    admit_frac: float = 0.75
    park_frac: float = 0.95
    cal: PaperCalibration = PaperCalibration()


@dataclass
class Sess:
    id: int
    replica: int
    context: int
    turn: int = 0
    running: bool = False
    parked: bool = False
    admitted: bool = False
    epoch: int = 0
    rehomed: bool = False
    rehome_counted: bool = False


@dataclass
class Replica:
    id: int
    alive: bool = True
    accepting: bool = True
    free_at: float = 0.0
    pool: OrderedDict = field(default_factory=OrderedDict)  # sid -> tokens, LRU order
    running: set = field(default_factory=set)
    admitted: set = field(default_factory=set)
    parked: deque = field(default_factory=deque)
    waiting: deque = field(default_factory=deque)  # new sessions waiting for admission

    def used(self) -> int:
        return sum(self.pool.values())


@dataclass
class Result:
    window_s: float
    hits: list[int]
    lookups: list[int]
    completed: list[int]
    in_system: list[int]
    moved_tokens: int = 0
    rehomed_hits: int = 0
    rehomed_lookups: int = 0
    evicted_by_move: int = 0

    def hit_ratio(self) -> list[float]:
        return [h / n if n else 1.0 for h, n in zip(self.hits, self.lookups)]


class DrainSim:
    def __init__(self, cfg: DrainConfig, seed: int) -> None:
        self.cfg, self.cal = cfg, cfg.cal
        self.rng = random.Random(seed)
        # Separate stream for arrivals so twins with different policies share them.
        self.arr_rng = random.Random(seed * 7919 + 1)
        self.think_rng = random.Random(seed * 104729 + 3)
        self.replicas = [Replica(i) for i in range(cfg.replicas)]
        self.sessions: dict[int, Sess] = {}
        self.events: list = []
        self.seq = itertools.count()
        self.ids = itertools.count()
        self.assigned: dict[int, int] = {}
        n = int(cfg.duration_s // 60) + 1
        self.res = Result(60.0, [0] * n, [0] * n, [0] * n, [0] * n)
        self._schedule_arrivals()
        if cfg.drain_at_s is not None:
            self.push(cfg.drain_at_s, "notice", 0)
        for m in range(n):
            self.push(m * 60.0 + 59.999, "sample", m)

    # -- events
    def push(self, t: float, kind: str, arg) -> None:
        heapq.heappush(self.events, (t, next(self.seq), kind, arg))

    def _schedule_arrivals(self) -> None:
        cfg, t = self.cfg, 0.0
        base = cfg.rate_per_replica * cfg.replicas
        peak = base * (1 + cfg.burst_extra)
        while True:  # thinning for the piecewise-constant rate
            t += self.arr_rng.expovariate(peak)
            if t >= cfg.duration_s:
                break
            in_burst = (cfg.burst_at_s is not None
                        and cfg.burst_at_s <= t < cfg.burst_at_s + cfg.burst_len_s)
            rate = peak if in_burst else base
            if self.arr_rng.random() < rate / peak:
                self.push(t, "arrive", None)

    def run(self) -> Result:
        while self.events:
            t, _, kind, arg = heapq.heappop(self.events)
            if t > self.cfg.duration_s:
                break
            getattr(self, f"_on_{kind}")(t, arg)
        return self.res

    def _minute(self, t: float) -> int:
        return min(int(t // 60), len(self.res.hits) - 1)

    # -- costs
    def prefill_s(self, tokens: int, full: bool) -> float:
        cal = self.cal
        cost = cal.prefill_per_token_s * tokens + (cal.prefill_intercept_s if full else 0.0)
        return max(cal.min_prefill_s, cost)

    # -- routing and admission
    def _live(self) -> list[Replica]:
        return [r for r in self.replicas if r.alive and r.accepting]

    def _route(self) -> Replica:
        return min(self._live(), key=lambda r: (len(r.admitted) + len(r.waiting), r.id))

    def _demand(self, r: Replica) -> int:
        return sum(self.sessions[s].context + self.cal.output_tokens for s in r.admitted)

    def _on_arrive(self, t: float, _) -> None:
        sid = next(self.ids)
        r = self._route()
        s = Sess(sid, r.id, self.cal.base_tokens)
        self.sessions[sid] = s
        r.waiting.append(sid)
        self._admit(t, r)

    def _admit(self, t: float, r: Replica) -> None:
        """Start parked sessions first, then new ones, while the budget allows."""
        cap = self.cal.pool_tokens
        while r.parked or r.waiting:
            queue = r.parked if r.parked else r.waiting
            sid = queue[0]
            s = self.sessions[sid]
            if self.cfg.budgeter and r.admitted and \
                    self._demand(r) + s.context + self.cal.output_tokens > \
                    self.cfg.admit_frac * cap:
                return
            queue.popleft()
            s.parked = False
            s.admitted = True
            r.admitted.add(sid)
            self._issue(t, s)

    def _issue(self, t: float, s: Sess) -> None:
        r = self.replicas[s.replica]
        m = self._minute(t)
        self.res.lookups[m] += 1
        hit = s.id in r.pool and r.pool[s.id] > 0
        if s.rehomed and not s.rehome_counted:
            s.rehome_counted = True
            self.res.rehomed_lookups += 1
            self.res.rehomed_hits += hit
        if hit:
            new = s.context - r.pool[s.id]
            self.res.hits[m] += 1
            r.pool.move_to_end(s.id)
        else:
            new = s.context
        self._make_room(r, s.context + self.cal.output_tokens, keep=s.id)
        r.pool[s.id] = s.context + self.cal.output_tokens
        r.pool.move_to_end(s.id)
        s.running = True
        r.running.add(s.id)
        start = max(t, r.free_at)
        r.free_at = start + self.prefill_s(new, full=not hit) + self.cal.decode_gpu_s
        s.epoch += 1
        self.push(r.free_at + self.cal.decode_wall_s, "done", (s.id, s.epoch))

    def _make_room(self, r: Replica, need: int, keep: int) -> int:
        evicted = 0
        while r.used() - r.pool.get(keep, 0) + need > self.cal.pool_tokens:
            victim = next((v for v in r.pool if v not in r.running and v != keep), None)
            if victim is None:
                break  # everything pinned: overcommit (vLLM would preempt)
            del r.pool[victim]
            evicted += 1
        return evicted

    def _on_done(self, t: float, arg: tuple[int, int]) -> None:
        sid, epoch = arg
        s = self.sessions.get(sid)
        if s is None or epoch != s.epoch or not s.running:
            return  # the turn was lost with its replica and reissued elsewhere
        r = self.replicas[s.replica]
        s.running = False
        r.running.discard(sid)
        self.res.completed[self._minute(t)] += 1
        s.turn += 1
        s.context += self.cal.output_tokens + self.cal.tool_tokens
        if s.turn >= self.cal.turns:
            r.admitted.discard(sid)
            r.pool.pop(sid, None)
            del self.sessions[sid]
            self._admit(t, r)
            return
        if self.cfg.budgeter and self._demand(r) > self.cfg.park_frac * self.cal.pool_tokens:
            r.admitted.discard(sid)
            s.admitted = False
            s.parked = True
            r.parked.append(sid)
            self._admit(t, r)
            return
        self.push(t + self.think_rng.expovariate(1 / self.cal.mean_think_s), "think", sid)

    def _on_think(self, t: float, sid: int) -> None:
        s = self.sessions.get(sid)
        if s is None:
            return
        r = self.replicas[s.replica]
        if not r.alive:
            s = self._rehome(t, s)
            r = self.replicas[s.replica]
            if not s.admitted:
                return
        self._issue(t, s)

    def _rehome(self, t: float, s: Sess) -> Sess:
        """A session whose replica is gone continues on a survivor."""
        old = self.replicas[s.replica]
        old.admitted.discard(s.id)
        s.rehomed = True
        target = self._target_for(s.id)
        s.replica = target.id
        if self.cfg.budgeter and target.admitted and \
                self._demand(target) + s.context > self.cfg.admit_frac * self.cal.pool_tokens:
            s.admitted = False
            s.parked = True
            target.parked.append(s.id)
        else:
            s.admitted = True
            target.admitted.add(s.id)
        return s

    def _target_for(self, sid: int) -> Replica:
        if sid in self.assigned:
            return self.replicas[self.assigned[sid]]
        r = min((r for r in self.replicas if r.alive and r.accepting),
                key=lambda r: (len(r.admitted) + len(r.parked), r.id))
        self.assigned[sid] = r.id
        return r

    # -- drain
    def _on_notice(self, t: float, idx: int) -> None:
        self.assigned = {}
        r = self.replicas[idx]
        r.accepting = False
        # Sessions not yet admitted move now (nothing to lose).
        for queue, parked in ((r.waiting, False), (r.parked, True)):
            while queue:
                sid = queue.popleft()
                s = self.sessions[sid]
                tgt = self._route()
                s.replica = tgt.id
                (tgt.parked if parked else tgt.waiting).append(sid)
                self._admit(t, tgt)
        self.push(t + self.cfg.notice_s, "gone", idx)
        self.push(t + self.cfg.replacement_delay_s, "replace", None)

    def _on_gone(self, t: float, idx: int) -> None:
        r = self.replicas[idx]
        self._move(r)
        r.alive = False
        # Running turns at the deadline are lost; their sessions retry on a survivor.
        for sid in list(r.running):
            s = self.sessions[sid]
            s.running = False
            r.running.discard(sid)
            s = self._rehome(t, s)
            if s.admitted:
                self._issue(t, s)
        r.pool.clear()
        # Idle admitted sessions are re-homed lazily at their next turn.

    def _move(self, src: Replica) -> None:
        cfg = self.cfg
        if cfg.move is Move.NONE:
            return
        idle = [sid for sid in reversed(src.pool) if sid not in src.running
                and sid in self.sessions]
        total = sum(src.pool[sid] for sid in idle)
        budget_tokens = min(cfg.move_bytes_per_s * cfg.notice_s / cfg.kv_bytes_per_token,
                            cfg.move_fraction * total)
        for sid in idle:
            tokens = src.pool[sid]
            if tokens > budget_tokens:
                break
            tgt = self._target_for(sid)
            if cfg.move is Move.FIT and tgt.used() + tokens > self.cal.pool_tokens:
                continue
            budget_tokens -= tokens
            self.res.evicted_by_move += self._make_room(tgt, tokens, keep=sid)
            tgt.pool[sid] = tokens
            # Inserted as least recent: it has not been used on this replica yet.
            tgt.pool.move_to_end(sid, last=cfg.moved_as_recent)
            self.res.moved_tokens += tokens

    def _on_replace(self, t: float, _) -> None:
        self.replicas.append(Replica(len(self.replicas), free_at=t))

    def _on_sample(self, t: float, m: int) -> None:
        self.res.in_system[m] = len(self.sessions)


# ---------------------------------------------------------------- analysis
def windows(series: list[float], start_min: int, width: int = 5) -> list[float]:
    return [statistics.mean(series[i:i + width])
            for i in range(start_min, len(series) - width + 1, width)]


def persistently_degraded(res: Result, after_min: int, threshold: float = 0.5) -> bool:
    """Paper's definition: from the first 5-min window with hit ratio < 0.5 after the
    trigger, every window to the end of the run is degraded."""
    hr = windows(res.hit_ratio(), after_min)
    first = next((i for i, h in enumerate(hr) if h < threshold), None)
    return first is not None and all(h < threshold for h in hr[first:])


def goodput(res: Result, start_min: int, end_min: int) -> float:
    return sum(res.completed[start_min:end_min]) / max(1, end_min - start_min)


def run(cfg: DrainConfig, seed: int) -> Result:
    return DrainSim(cfg, seed).run()


def with_(cfg: DrainConfig, **kw) -> DrainConfig:
    return replace(cfg, **kw)
