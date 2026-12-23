"""Restore-path profiling for the deadline write-back plugin (opt-in).

Load it in place of kvevac.vllm_plugin.manager (same spec name, other module):

    "kv_connector_extra_config": {
        "spec_name": "DeadlineTieringOffloadingSpec",
        "spec_module_path": "kvevac.vllm_plugin.profiled", ...}

and set KVEVAC_RESTORE_PROFILE=/path/profile.jsonl. With the variable unset, the spec
here builds exactly what kvevac.vllm_plugin.manager builds (the same manager class, an
untouched GPU worker), so the flag is the only switch. It lives in its own module so
manager.py, which the generated AWS runner embeds, stays as it is.

What it records (kvevac.vllm_plugin.restore_profile): per request, in the scheduler
process, the time of the first offload lookup, the first secondary-tier hit
(promotion), the promotion's submission to and completion by the fs tier's read pool
(with the pool's own read time and bytes), the GPU load being issued, and the load
being reported done; per CPU->GPU load job, in each GPU worker, its CUDA-event time and
bytes, and whether the CPU tier is pinned.
"""

from __future__ import annotations

from collections.abc import Collection

from typing_extensions import override
from vllm.logger import init_logger
from vllm.v1.kv_offload.base import (
    LoadStoreSpec,
    LookupResult,
    OffloadingManager,
    OffloadKey,
    ReqContext,
    RequestOffloadingContext,
    ScheduleEndContext,
)
from vllm.v1.kv_offload.tiering.base import JobResult
from vllm.v1.kv_offload.tiering.manager import JobMetadata

from kvevac.vllm_plugin import manager as base
from kvevac.vllm_plugin.restore_profile import (
    JsonlSink,
    RestoreRecorder,
    instrument_worker,
    profile_path,
)

logger = init_logger(__name__)


class ProfiledDeadlineTieringOffloadingManager(base.DeadlineTieringOffloadingManager):
    """Adds restore timestamps to every hook a restore goes through. Each override calls
    upstream and returns its result unchanged."""

    _recorder: RestoreRecorder

    @override
    def on_new_request(self, req_context: ReqContext, *,
                       exclude_tier_idx: int | None = None) -> RequestOffloadingContext:
        self._recorder.on_new(req_context.req_id, self._session_of(req_context))
        return super().on_new_request(req_context, exclude_tier_idx=exclude_tier_idx)

    @override
    def lookup(self, key: OffloadKey, req_context: ReqContext, *,
               exclude_tier_idx: int | None = None) -> LookupResult:
        result = super().lookup(key, req_context, exclude_tier_idx=exclude_tier_idx)
        self._recorder.on_lookup(req_context.req_id, result.name)
        return result

    @override
    def _initiate_promotion(self, tier_idx: int, key: OffloadKey,
                            req_context: ReqContext) -> bool:
        promoted = super()._initiate_promotion(tier_idx, key, req_context)
        self._recorder.on_promote(req_context.req_id, promoted)
        return promoted

    @override
    def _register_job(self, transfer_job, tier_idx: int) -> None:
        super()._register_job(transfer_job, tier_idx)
        if transfer_job.is_promotion:  # secondary tier -> CPU tier read
            self._recorder.on_read_submit(transfer_job.req_context.req_id,
                                          len(transfer_job.keys))

    @override
    def _complete_promotion(self, job_metadata: JobMetadata,
                            completed_job: JobResult) -> None:
        super()._complete_promotion(job_metadata, completed_job)
        job = job_metadata.transfer_job
        self._recorder.on_read_done(job.req_context.req_id, len(job.keys),
                                    completed_job.transfer_time,
                                    completed_job.transfer_bytes, completed_job.success)

    @override
    def prepare_load(self, keys: Collection[OffloadKey],
                     req_context: ReqContext) -> LoadStoreSpec:
        self._recorder.on_admit(req_context.req_id, len(keys))
        return super().prepare_load(keys, req_context)

    @override
    def complete_load(self, keys: Collection[OffloadKey], req_context: ReqContext) -> None:
        super().complete_load(keys, req_context)
        self._recorder.on_h2d_done(req_context.req_id)

    @override
    def on_schedule_end(self, context: ScheduleEndContext) -> None:
        super().on_schedule_end(context)
        self._recorder.on_step()

    @override
    def on_request_finished(self, req_context: ReqContext, **kwargs) -> None:
        super().on_request_finished(req_context, **kwargs)
        record = self._recorder.on_finished(req_context.req_id)
        if record and record.get("read_jobs"):
            logger.info("kvevac restore profile %s: %d keys in %d read jobs, %.2f GB",
                        record.get("session"), record["read_keys"], record["read_jobs"],
                        record["read_bytes"] / 1e9)


class DeadlineTieringOffloadingSpec(base.DeadlineTieringOffloadingSpec):
    """kvevac.vllm_plugin.manager's spec, profiled when KVEVAC_RESTORE_PROFILE is set."""

    @override
    def get_manager(self) -> OffloadingManager:
        manager = super().get_manager()
        path = profile_path()
        if path is None or isinstance(manager, ProfiledDeadlineTieringOffloadingManager):
            return manager
        # The parent just adopted it as DeadlineTieringOffloadingManager; same object,
        # same state, one subclass further down.
        manager.__class__ = ProfiledDeadlineTieringOffloadingManager
        assert isinstance(manager, ProfiledDeadlineTieringOffloadingManager)
        manager._recorder = RestoreRecorder(JsonlSink(path))
        logger.info("kvevac: restore profiling on, writing %s", path)
        return manager

    def create_worker(self, *args, **kwargs):
        """Upstream's GPU worker; its CPU->GPU loads are timed when profiling is on."""
        worker = super().create_worker(*args, **kwargs)
        path = profile_path()
        if path is not None:
            instrument_worker(worker, JsonlSink(path))
        return worker
