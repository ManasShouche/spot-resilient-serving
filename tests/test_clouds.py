"""GCP and Azure notice sources against local mocks of their metadata servers.

These check the request/response formats and the deadline arithmetic only. Neither
source has been run on a real GCP or Azure VM."""

import json
import threading
import urllib.error
import urllib.request
from datetime import UTC, datetime

import pytest

from kvevac.notice.clouds import (
    AZURE_EVENTS_PATH,
    GCP_PREEMPTED_PATH,
    AzureScheduledEventsSource,
    GcpMetadataSource,
    MockAzureScheduledEvents,
    MockGcpMetadata,
    detect_source,
    make_source,
)
from kvevac.notice.handler import SpotNoticeHandler
from kvevac.notice.imds import AwsImdsSource, MockIMDS, NoticeWatcher

UNREACHABLE = "http://127.0.0.1:9"  # discard port: connection refused


# ------------------------------------------------------------------------------ GCP
def test_gcp_mock_requires_metadata_flavor_header() -> None:
    with MockGcpMetadata() as gcp:
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(gcp.base_url + GCP_PREEMPTED_PATH)
        assert error.value.code == 403


def test_gcp_default_notice_is_only_the_shutdown_window() -> None:
    with MockGcpMetadata() as gcp:
        source = GcpMetadataSource(gcp.base_url)
        assert source.poll_interruption() is None
        gcp.preempt()
        notice = source.poll_interruption()
    assert notice is not None
    assert notice.provider == "gcp" and notice.deadline_estimated
    assert notice.notice_s == pytest.approx(30.0, abs=0.01)


def test_gcp_preview_notice_duration_extends_the_deadline() -> None:
    with MockGcpMetadata() as gcp:
        gcp.preempt()
        notice = GcpMetadataSource(gcp.base_url, notice_duration_s=120).poll_interruption()
    assert notice is not None and notice.notice_s == pytest.approx(150.0, abs=0.01)


# ---------------------------------------------------------------------------- Azure
def test_azure_mock_rejects_requests_without_header_or_api_version() -> None:
    with MockAzureScheduledEvents() as azure:
        url = azure.base_url + AZURE_EVENTS_PATH
        for request in (urllib.request.Request(url + "?api-version=2020-07-01"),
                        urllib.request.Request(url, headers={"Metadata": "true"})):
            with pytest.raises(urllib.error.HTTPError) as error:
                urllib.request.urlopen(request)
            assert error.value.code == 400


def test_azure_preempt_deadline_is_not_before() -> None:
    with MockAzureScheduledEvents(vm_name="node-a") as azure:
        source = AzureScheduledEventsSource(azure.base_url)
        assert source.poll_interruption() is None
        not_before = azure.schedule(notice_s=30)
        notice = source.poll_interruption()
    assert source.vm_name == "node-a"  # read from IMDS
    assert notice is not None and notice.action == "preempt" and notice.provider == "azure"
    assert notice.terminate_at == not_before
    assert 28 < notice.notice_s <= 30.5


def test_azure_ignores_events_for_other_vms_and_other_types() -> None:
    with MockAzureScheduledEvents(vm_name="node-a") as azure:
        azure.schedule(resources=["node-b"])
        azure.schedule(event_type="Freeze", notice_s=900)
        assert AzureScheduledEventsSource(azure.base_url).poll_interruption() is None


def test_azure_acknowledge_starts_the_event() -> None:
    with MockAzureScheduledEvents() as azure:
        azure.schedule()
        source = AzureScheduledEventsSource(azure.base_url)
        source.poll_interruption()
        assert source.acknowledge() == 200
        assert azure.acknowledged == ["E0001"]
        event = azure.document()["Events"][0]
        assert event["EventStatus"] == "Started" and event["NotBefore"] == ""
        # A started event means the VM is going now.
        notice = source.poll_interruption()
    assert notice is not None and notice.notice_s <= 0.5


# ------------------------------------------------------------------------ detection
def test_detect_tells_the_three_clouds_apart() -> None:
    with MockIMDS() as aws, MockGcpMetadata() as gcp, MockAzureScheduledEvents() as azure:
        found = {
            name: detect_source(aws_url=a, gcp_url=g, azure_url=z, timeout_s=0.5)
            for name, (a, g, z) in {
                "aws": (aws.base_url, UNREACHABLE, UNREACHABLE),
                "gcp": (UNREACHABLE, gcp.base_url, UNREACHABLE),
                # Azure listens where EC2 does; the IMDSv2 token PUT must not match it.
                "azure": (azure.base_url, UNREACHABLE, azure.base_url),
                "none": (UNREACHABLE, UNREACHABLE, UNREACHABLE),
            }.items()}
    assert isinstance(found["aws"], AwsImdsSource)
    assert isinstance(found["gcp"], GcpMetadataSource)
    assert isinstance(found["azure"], AzureScheduledEventsSource)
    assert found["none"] is None


def test_make_source_rejects_unknown_provider() -> None:
    with pytest.raises(ValueError):
        make_source("oracle")


# ------------------------------------------------------------- same handler, any cloud
@pytest.mark.parametrize("provider", ["aws", "gcp", "azure"])
def test_handler_writes_the_same_flush_request_on_every_cloud(tmp_path, provider) -> None:
    from kvevac.vllm_plugin.core import read_flush_request
    control = tmp_path / "flush.json"
    log = tmp_path / "timeline.jsonl"
    mocks = {"aws": MockIMDS, "gcp": MockGcpMetadata, "azure": MockAzureScheduledEvents}
    with mocks[provider]() as mock:
        source = make_source(provider, mock.base_url)
        handler = SpotNoticeHandler(source=source, log_path=log, poll_s=0.05,
                                    flush_control=control).start()
        if provider == "aws":
            expected = mock.schedule_interruption(notice_s=120, after_s=0.05)
        elif provider == "gcp":
            mock.preempt()
            expected = None
        else:
            expected = mock.schedule(notice_s=30)
        assert handler.interrupted.wait(5)
        handler.stop()
    request = read_flush_request(control, last_seq=0)
    assert request is not None
    notice = next(json.loads(line) for line in log.read_text().splitlines()
                  if json.loads(line)["event"] == "interruption_notice")
    assert notice["provider"] == provider
    assert notice["deadline_estimated"] == (provider == "gcp")
    if expected is not None:
        assert abs(request.deadline_unix - expected.timestamp()) < 1.0
    else:
        assert 29 < request.deadline_unix - datetime.now(UTC).timestamp() <= 30.5


def test_watcher_survives_a_malformed_body() -> None:
    class Flaky:
        provider = "test"
        calls = 0

        def poll_rebalance(self):
            return None

        def poll_interruption(self):
            Flaky.calls += 1
            if Flaky.calls == 1:
                raise ValueError("bad json")
            from kvevac.notice.imds import Interruption
            now = datetime.now(UTC)
            return Interruption("preempt", now, now, provider="test")

    done = threading.Event()
    watcher = NoticeWatcher(Flaky(), poll_s=0.01, on_interruption=lambda _: done.set()).start()
    assert done.wait(2)
    watcher.stop()
