"""Preemption-notice sources for GCP and Azure, local mocks of their metadata servers,
and provider auto-detection.

STATUS: these two sources have only been run against the mocks below, never on a real
GCP or Azure VM. The endpoint formats follow each provider's public documentation as
of December 2026 (checked against search snippets of the docs; re-check before a real
run). The AWS source (kvevac.notice.imds) is the one measured on hardware.

How much warning each cloud gives (the budget the planner spends):

- AWS EC2 Spot: an instance action with an absolute termination `time`, about 120 s
  ahead (measured once: 118 s announced, at least 97 s of observed life). An earlier
  rebalance recommendation is best-effort.
- GCP Spot VMs: the metadata value `instance/preempted` turns TRUE. There is no
  termination timestamp. By default (preemption notice duration 0) the ACPI soft-off
  follows immediately and the guest gets a best-effort shutdown period of up to 30 s.
  A Preview option (`gcloud beta compute instances create --provisioning-model=SPOT
  --preemption-notice-duration=120s`) inserts 120 s between the metadata signal and
  soft-off. The source must therefore be told which one the VM was created with, and
  it reports `deadline_estimated=True`.
- Azure Spot VMs: Scheduled Events reports an event with EventType "Preempt" and a
  `NotBefore` time; the documented minimum notice for Preempt is 30 s.

So the same evacuation planner gets ~120 s on AWS, ~30 s on Azure, and either ~30 s or
~150 s on GCP depending on a creation-time flag. On the AgentX trace, evacuation
recovers 46-49% of reclaim-induced recompute at 120 s but only 8-15% at 30 s
(docs/phase1c-results.md), so the method's value is cloud-dependent.
"""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime, parsedate_to_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from kvevac.notice.imds import REAL_IMDS, TOKEN_PATH, TTL_HEADER, AwsImdsSource, Interruption

# ------------------------------------------------------------------------------- GCP
REAL_GCP_METADATA = "http://metadata.google.internal"
GCP_PREEMPTED_PATH = "/computeMetadata/v1/instance/preempted"
GCP_HEADER = ("Metadata-Flavor", "Google")
GCP_SHUTDOWN_S = 30.0
"""Documented as best-effort and *up to* 30 s, so treat it as an upper bound."""


class GcpMetadataSource:
    """Watches `instance/preempted` on the GCP metadata server.

    `notice_duration_s` must match the VM's `--preemption-notice-duration` (0 by
    default, 120 with the Preview option); the metadata server does not say."""

    provider = "gcp"

    def __init__(self, base_url: str = REAL_GCP_METADATA, *, notice_duration_s: float = 0.0,
                 shutdown_s: float = GCP_SHUTDOWN_S, timeout_s: float = 1.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.notice_duration_s = notice_duration_s
        self.shutdown_s = shutdown_s
        self.timeout_s = timeout_s

    def poll_rebalance(self) -> datetime | None:
        return None  # GCP has no early warning comparable to EC2 rebalance

    def poll_interruption(self) -> Interruption | None:
        request = urllib.request.Request(self.base_url + GCP_PREEMPTED_PATH,
                                         headers=dict([GCP_HEADER]))
        with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
            value = response.read().decode().strip().upper()
        if value != "TRUE":
            return None
        now = datetime.now(UTC)
        return Interruption("preempt",
                            now + timedelta(seconds=self.notice_duration_s + self.shutdown_s),
                            now, provider=self.provider, deadline_estimated=True)


# ----------------------------------------------------------------------------- Azure
REAL_AZURE_IMDS = "http://169.254.169.254"
AZURE_EVENTS_PATH = "/metadata/scheduledevents"
AZURE_NAME_PATH = "/metadata/instance/compute/name"
AZURE_API_VERSION = "2020-07-01"
AZURE_HEADER = ("Metadata", "true")
AZURE_INTERRUPTING = ("Preempt", "Terminate")
"""Event types after which the VM is gone. Preempt is the Spot eviction; Terminate is
a user- or scale-set-initiated delete, which loses the KV just the same."""


def _rfc1123(moment: datetime) -> str:
    return format_datetime(moment.astimezone(UTC), usegmt=True)


class AzureScheduledEventsSource:
    """Watches Azure Scheduled Events for a Preempt (or Terminate) of this VM.

    Events can name several VMs (availability sets), so only those whose `Resources`
    include this VM's name count. The name is read from IMDS unless given."""

    provider = "azure"

    def __init__(self, base_url: str = REAL_AZURE_IMDS, *, vm_name: str | None = None,
                 api_version: str = AZURE_API_VERSION, timeout_s: float = 2.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.vm_name = vm_name
        self.api_version = api_version
        self.timeout_s = timeout_s
        self.last_event_id: str | None = None

    def _url(self, path: str, **query: str) -> str:
        return (self.base_url + path + "?"
                + urllib.parse.urlencode({"api-version": self.api_version, **query}))

    def _name(self) -> str:
        if self.vm_name is None:
            url = self.base_url + AZURE_NAME_PATH + "?api-version=2021-02-01&format=text"
            request = urllib.request.Request(url, headers=dict([AZURE_HEADER]))
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                self.vm_name = response.read().decode().strip()
        return self.vm_name

    def poll_rebalance(self) -> datetime | None:
        return None

    def poll_interruption(self) -> Interruption | None:
        request = urllib.request.Request(self._url(AZURE_EVENTS_PATH),
                                         headers=dict([AZURE_HEADER]))
        with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
            document = json.loads(response.read().decode())
        name = self._name()
        now = datetime.now(UTC)
        for event in document.get("Events", []):
            if event.get("EventType") not in AZURE_INTERRUPTING:
                continue
            if name not in event.get("Resources", []):
                continue
            not_before = event.get("NotBefore") or ""
            # An empty NotBefore means the event has Started: assume the VM is going now.
            terminate_at = parsedate_to_datetime(not_before) if not_before else now
            self.last_event_id = event.get("EventId")
            return Interruption(event["EventType"].lower(), terminate_at, now,
                                provider=self.provider)
        return None

    def acknowledge(self, event_id: str | None = None) -> int:
        """Approve the event so Azure may proceed before NotBefore. Only useful once
        evacuation has finished; never call it earlier, as it shortens the window."""
        event_id = event_id or self.last_event_id
        if not event_id:
            raise ValueError("no event to acknowledge")
        body = json.dumps({"StartRequests": [{"EventId": event_id}]}).encode()
        request = urllib.request.Request(self._url(AZURE_EVENTS_PATH), data=body,
                                         method="POST",
                                         headers={**dict([AZURE_HEADER]),
                                                  "Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
            return response.status


# ------------------------------------------------------------------------ detection
def _probe(request: urllib.request.Request, timeout_s: float,
           check: Callable[[object], bool] = lambda _: True) -> bool:
    try:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return check(response)
    except (urllib.error.URLError, TimeoutError, OSError, ValueError):
        return False


def detect_source(*, aws_url: str = REAL_IMDS, gcp_url: str = REAL_GCP_METADATA,
                  azure_url: str = REAL_AZURE_IMDS, timeout_s: float = 0.5,
                  gcp_notice_duration_s: float = 0.0):
    """Return the notice source for the cloud this process runs on, or None.

    AWS and Azure share 169.254.169.254, so they are told apart by protocol: only EC2
    answers the IMDSv2 token PUT, only Azure answers /metadata/instance with
    `Metadata: true`, and GCP answers with a `Metadata-Flavor: Google` header."""
    gcp = urllib.request.Request(gcp_url.rstrip("/") + "/computeMetadata/v1/",
                                 headers=dict([GCP_HEADER]))
    if _probe(gcp, timeout_s, lambda r: r.headers.get("Metadata-Flavor") == "Google"):
        return GcpMetadataSource(gcp_url, notice_duration_s=gcp_notice_duration_s)
    aws = urllib.request.Request(aws_url.rstrip("/") + TOKEN_PATH, method="PUT",
                                 headers={TTL_HEADER: "60"})
    if _probe(aws, timeout_s):
        return AwsImdsSource(aws_url)
    azure = urllib.request.Request(azure_url.rstrip("/") + "/metadata/instance?api-version="
                                   + "2021-02-01", headers=dict([AZURE_HEADER]))
    if _probe(azure, timeout_s):
        return AzureScheduledEventsSource(azure_url)
    return None


def make_source(provider: str, url: str | None = None, *, gcp_notice_duration_s: float = 0.0,
                azure_vm_name: str | None = None):
    """Build a source by name: aws, gcp, azure or auto."""
    if provider == "aws":
        return AwsImdsSource(url or REAL_IMDS)
    if provider == "gcp":
        return GcpMetadataSource(url or REAL_GCP_METADATA,
                                 notice_duration_s=gcp_notice_duration_s)
    if provider == "azure":
        return AzureScheduledEventsSource(url or REAL_AZURE_IMDS, vm_name=azure_vm_name)
    if provider == "auto":
        source = detect_source(gcp_notice_duration_s=gcp_notice_duration_s)
        if source is None:
            raise RuntimeError("no cloud metadata server answered (aws, gcp, azure)")
        return source
    raise ValueError(f"unknown provider {provider!r}")


# ---------------------------------------------------------------------------- mocks
class _MockServer:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self):
        self._thread.start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def __enter__(self):
        return self.start()

    def __exit__(self, *_: object) -> None:
        self.stop()

    def handle(self, method: str, path: str, headers, body: bytes
               ) -> tuple[int, dict[str, str], str]:
        raise NotImplementedError

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_: object) -> None:
                return

            def _serve(self, method: str) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                status, headers, text = mock.handle(method, self.path, self.headers, body)
                data = text.encode()
                self.send_response(status)
                for key, value in headers.items():
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:  # noqa: N802
                self._serve("GET")

            def do_POST(self) -> None:  # noqa: N802
                self._serve("POST")

            def do_PUT(self) -> None:  # noqa: N802
                self._serve("PUT")

        return Handler


class MockGcpMetadata(_MockServer):
    """GCP metadata server: 403 without `Metadata-Flavor: Google`, every answer carries
    that header, `instance/preempted` is FALSE until `preempt()`."""

    def __init__(self) -> None:
        super().__init__()
        self.preempted = False

    def preempt(self) -> None:
        with self._lock:
            self.preempted = True

    def handle(self, method, path, headers, body):
        flavor = {"Metadata-Flavor": "Google"}
        if headers.get("Metadata-Flavor") != "Google":
            return 403, flavor, ""
        route = urllib.parse.urlsplit(path).path
        if method == "GET" and route == GCP_PREEMPTED_PATH:
            with self._lock:
                return 200, flavor, "TRUE" if self.preempted else "FALSE"
        if method == "GET" and route == "/computeMetadata/v1/":
            return 200, flavor, "instance/\nproject/\n"
        return 404, flavor, ""


@dataclass
class _AzureEvent:
    event_id: str
    event_type: str
    resources: list[str]
    not_before: datetime
    status: str = "Scheduled"
    extra: dict = field(default_factory=dict)


class MockAzureScheduledEvents(_MockServer):
    """Azure IMDS Scheduled Events: 400 without `Metadata: true` or api-version,
    DocumentIncarnation bumps on every change, POST StartRequests starts an event."""

    def __init__(self, vm_name: str = "kvevac-vm") -> None:
        super().__init__()
        self.vm_name = vm_name
        self.incarnation = 1
        self.events: dict[str, _AzureEvent] = {}
        self.acknowledged: list[str] = []

    def schedule(self, *, event_type: str = "Preempt", notice_s: float = 30.0,
                 resources: list[str] | None = None) -> datetime:
        not_before = datetime.now(UTC).replace(microsecond=0) + timedelta(seconds=notice_s)
        with self._lock:
            event_id = f"E{len(self.events) + 1:04d}"
            self.events[event_id] = _AzureEvent(event_id, event_type,
                                                resources or [self.vm_name], not_before)
            self.incarnation += 1
        return not_before

    def document(self) -> dict:
        with self._lock:
            return {"DocumentIncarnation": self.incarnation, "Events": [
                {"EventId": e.event_id, "EventType": e.event_type,
                 "ResourceType": "VirtualMachine", "Resources": e.resources,
                 "EventStatus": e.status,
                 "NotBefore": "" if e.status == "Started" else _rfc1123(e.not_before),
                 "Description": "", "EventSource": "Platform", "DurationInSeconds": -1}
                for e in self.events.values()]}

    def handle(self, method, path, headers, body):
        if headers.get("Metadata") != "true":
            return 400, {}, json.dumps({"error": "Bad request. Required metadata header"})
        parts = urllib.parse.urlsplit(path)
        query = urllib.parse.parse_qs(parts.query)
        if "api-version" not in query:
            return 400, {}, json.dumps({"error": "Bad request. api-version missing"})
        json_type = {"Content-Type": "application/json"}
        if parts.path == AZURE_NAME_PATH and method == "GET":
            return 200, {"Content-Type": "text/plain"}, self.vm_name
        if parts.path == "/metadata/instance" and method == "GET":
            return 200, json_type, json.dumps({"compute": {"name": self.vm_name}})
        if parts.path == AZURE_EVENTS_PATH and method == "GET":
            return 200, json_type, json.dumps(self.document())
        if parts.path == AZURE_EVENTS_PATH and method == "POST":
            try:
                requests = json.loads(body)["StartRequests"]
            except (ValueError, KeyError):
                return 400, {}, ""
            with self._lock:
                for item in requests:
                    event = self.events.get(item.get("EventId"))
                    if event:
                        event.status = "Started"
                        self.acknowledged.append(event.event_id)
                self.incarnation += 1
            return 200, {}, ""
        return 404, {}, ""
