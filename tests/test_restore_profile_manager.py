"""kvevac.vllm_plugin.profiled against a stand-in for vLLM's tiering API.

vLLM is not installed for the unit tests, so this builds the few vLLM modules that
kvevac.vllm_plugin.manager and .profiled import, with a TieringOffloadingManager that
only logs which hooks ran. It checks wiring, not vLLM: with the flag unset the spec
returns the plain DeadlineTieringOffloadingManager and an untouched worker; with it
set, a restore through the hooks yields one profile record.
"""

import enum
import importlib
import sys
import types
from dataclasses import dataclass, field
from typing import Any

import pytest

from kvevac.vllm_plugin.restore_profile import ENV_VAR, breakdown, load_profile


class LookupResult(enum.Enum):
    HIT = 1
    HIT_PENDING = 2
    RETRY = 3
    MISS = 4


@dataclass
class ReqContext:
    req_id: str
    kv_transfer_params: dict | None = None


@dataclass
class TransferJob:
    job_id: int
    keys: list
    is_promotion: bool
    req_context: ReqContext


@dataclass
class JobResult:
    job_id: int
    success: bool
    transfer_time: float | None = None
    transfer_bytes: int | None = None


@dataclass
class JobMetadata:
    transfer_job: TransferJob
    tier_idx: int


@dataclass
class FakeManager:
    calls: list = field(default_factory=list)

    def on_new_request(self, req_context, *, exclude_tier_idx=None):
        self.calls.append("on_new_request")
        return "ctx"

    def lookup(self, key, req_context, *, exclude_tier_idx=None):
        self.calls.append("lookup")
        return LookupResult.HIT_PENDING

    def _initiate_promotion(self, tier_idx, key, req_context):
        self.calls.append("_initiate_promotion")
        return True

    def _register_job(self, transfer_job, tier_idx):
        self.calls.append("_register_job")

    def _complete_promotion(self, job_metadata, completed_job):
        self.calls.append("_complete_promotion")

    def prepare_load(self, keys, req_context):
        self.calls.append("prepare_load")
        return "spec"

    def complete_load(self, keys, req_context):
        self.calls.append("complete_load")

    def on_schedule_end(self, context):
        self.calls.append("on_schedule_end")

    def on_request_finished(self, req_context, *, exclude_tier_idx=None):
        self.calls.append("on_request_finished")


class FakeSpec:
    def __init__(self, extra_config: dict) -> None:
        self.extra_config = extra_config
        self.tokens_per_block = [16]
        self.blocks_per_chunk = 1
        self.kv_bytes_per_chunk = 16 * 131072
        self._manager = None

    def get_manager(self):
        if self._manager is None:
            self._manager = FakeManager()
        return self._manager

    def create_worker(self, kv_caches: Any):
        return types.SimpleNamespace(submit_load=lambda *a: True, get_finished=lambda: [],
                                     marker="upstream")


@pytest.fixture
def plugin(monkeypatch):
    def module(name: str, **attrs) -> None:
        mod = types.ModuleType(name)
        mod.__dict__.update(attrs)
        monkeypatch.setitem(sys.modules, name, mod)

    class Logger:
        def info(self, *a, **k) -> None:
            pass

    for pkg in ("vllm", "vllm.v1", "vllm.v1.kv_offload", "vllm.v1.kv_offload.tiering"):
        module(pkg)
    module("vllm.logger", init_logger=lambda name: Logger())
    module("vllm.v1.kv_offload.base", LookupResult=LookupResult, OffloadingManager=object,
           OffloadKey=object, PrepareStoreOutput=object, ReqContext=ReqContext,
           RequestOffloadingContext=object, ScheduleEndContext=object, LoadStoreSpec=object)
    module("vllm.v1.kv_offload.tiering.base", JobResult=JobResult,
           SecondaryTierManager=object)
    module("vllm.v1.kv_offload.tiering.manager", JobMetadata=JobMetadata,
           TieringOffloadingManager=FakeManager)
    module("vllm.v1.kv_offload.tiering.spec", TieringOffloadingSpec=FakeSpec)
    for name in ("kvevac.vllm_plugin.manager", "kvevac.vllm_plugin.profiled"):
        monkeypatch.delitem(sys.modules, name, raising=False)
    profiled = importlib.import_module("kvevac.vllm_plugin.profiled")
    yield profiled
    package = sys.modules["kvevac.vllm_plugin"]
    for name in ("manager", "profiled"):
        sys.modules.pop(f"kvevac.vllm_plugin.{name}", None)
        package.__dict__.pop(name, None)


CONFIG = {"kvevac": {"cascade_mode": "write_through"}}


def test_flag_off_builds_the_plain_manager_and_worker(plugin, monkeypatch) -> None:
    monkeypatch.delenv(ENV_VAR, raising=False)
    spec = plugin.DeadlineTieringOffloadingSpec(CONFIG)
    manager = spec.get_manager()
    assert type(manager) is plugin.base.DeadlineTieringOffloadingManager
    assert not hasattr(manager, "_recorder")
    worker = spec.create_worker(None)
    assert worker.marker == "upstream" and worker.get_finished.__name__ == "<lambda>"


def test_flag_on_records_a_restore(plugin, monkeypatch, tmp_path) -> None:
    path = tmp_path / "profile.jsonl"
    monkeypatch.setenv(ENV_VAR, str(path))
    spec = plugin.DeadlineTieringOffloadingSpec(CONFIG)
    manager = spec.get_manager()
    assert type(manager) is plugin.ProfiledDeadlineTieringOffloadingManager
    assert spec.get_manager() is manager  # idempotent
    ctx = ReqContext("req-1", {"kvevac_session_id": "s-long"})
    assert manager.on_new_request(ctx) == "ctx"
    assert manager.lookup("k1", ctx) is LookupResult.HIT_PENDING
    assert manager._initiate_promotion(0, "k1", ctx) is True
    job = TransferJob(1, ["k1", "k2"], True, ctx)
    manager._register_job(job, 0)
    manager._register_job(TransferJob(2, ["k3"], False, ctx), 0)  # a store: not a read
    manager._complete_promotion(JobMetadata(job, 0), JobResult(1, True, 0.4, 4 << 20))
    manager.on_schedule_end(None)
    assert manager.prepare_load(["k1", "k2"], ctx) == "spec"
    manager.complete_load(["k1", "k2"], ctx)
    manager.on_request_finished(ctx, exclude_tier_idx=None)
    assert manager.calls == ["on_new_request", "lookup", "_initiate_promotion",
                             "_register_job", "_register_job", "_complete_promotion",
                             "on_schedule_end", "prepare_load", "complete_load",
                             "on_request_finished"]
    requests, _, _ = load_profile(path)
    (record,) = requests
    assert record["session"] == "s-long" and record["read_jobs"] == 1
    assert record["read_keys"] == 2 and record["load_keys"] == 2
    bd = breakdown(record)
    assert bd["read_io_s"] == pytest.approx(0.4) and bd["h2d_s"] is not None
    worker = spec.create_worker(None)
    assert worker.get_finished.__name__ == "profiled_get_finished"
