"""Metrics (Prometheus) and tracing (OpenTelemetry) for a MatrixServer.

Both are off by default and need an extra: ``fast-chat-server[metrics]`` and
``fast-chat-server[tracing]``. When off, every call here is a no-op.

Metrics live in a registry per MatrixServer (several servers can share a
process, as in tests). Behind several worker processes, set
``PROMETHEUS_MULTIPROC_DIR`` and every worker serves the totals of all of them.

Tracing uses the host application's global tracer provider by default, so a
host that already set up OpenTelemetry gets our spans in its traces. With
``tracing.exporter = "otlp"`` (or ``"console"``) the server sets up its own
provider instead, without touching the global one. Trace context travels to
other servers in federation requests (W3C ``traceparent``), so a message can
be followed from one department's server to the next.
"""

from __future__ import annotations

import contextlib
import logging
import os
import time
from collections.abc import Iterator
from typing import TYPE_CHECKING, Any

from fast_chat_server import __version__

if TYPE_CHECKING:
    from starlette.types import ASGIApp, Message, Receive, Scope, Send

    from fast_chat_server.settings import Settings

logger = logging.getLogger(__name__)

# Event types counted by name; anything else is "other_state" or "other".
_EVENT_TYPES = {
    "m.room.message",
    "m.room.member",
    "m.reaction",
    "m.room.redaction",
    "m.room.encrypted",
    "m.room.create",
    "m.room.power_levels",
    "m.room.name",
    "m.room.topic",
}
_HTTP_BUCKETS = (0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 60)


def event_type_label(event_type: str, is_state: bool) -> str:
    if event_type in _EVENT_TYPES:
        return event_type
    return "other_state" if is_state else "other"


class _Noop:
    """Stands in for a metric when metrics are off."""

    def labels(self, *_args: Any, **_kwargs: Any) -> _Noop:
        return self

    def inc(self, *_args: Any) -> None:
        pass

    def dec(self, *_args: Any) -> None:
        pass

    def set(self, *_args: Any) -> None:
        pass

    def observe(self, *_args: Any) -> None:
        pass


class Metrics:
    """The server's metrics. Attributes are prometheus_client metrics (or no-ops)."""

    def __init__(self, settings: Settings) -> None:
        self.enabled = settings.metrics.enabled
        if not self.enabled:
            self.registry = None
            noop = _Noop()
            for name in self._NAMES:
                setattr(self, name, noop)
            return
        try:
            import prometheus_client as prom
        except ImportError as exc:  # pragma: no cover - depends on the environment
            raise RuntimeError(
                "metrics.enabled needs prometheus-client: install fast-chat-server[metrics]"
            ) from exc
        self.registry = prom.CollectorRegistry(auto_describe=True)
        r = self.registry
        self.info = prom.Gauge(
            "fcs_info",
            "Server identity",
            ["server_name", "version"],
            registry=r,
            multiprocess_mode="max",
        )
        self.info.labels(settings.server_name, __version__).set(1)
        self.http_requests = prom.Counter(
            "fcs_http_requests",
            "HTTP requests handled",
            ["api", "method", "route", "status"],
            registry=r,
        )
        self.http_duration = prom.Histogram(
            "fcs_http_request_duration_seconds",
            "Time to handle an HTTP request",
            ["api", "method", "route"],
            buckets=_HTTP_BUCKETS,
            registry=r,
        )
        self.http_in_flight = prom.Gauge(
            "fcs_http_requests_in_flight",
            "HTTP requests being handled (long-polling sync included)",
            ["api"],
            registry=r,
            multiprocess_mode="livesum",
        )
        self.events = prom.Counter(
            "fcs_events_persisted", "Events stored", ["source", "type"], registry=r
        )
        self.federation_requests = prom.Counter(
            "fcs_federation_outgoing_requests",
            "Requests made to other servers",
            ["destination", "endpoint", "result"],
            registry=r,
        )
        self.federation_duration = prom.Histogram(
            "fcs_federation_outgoing_request_duration_seconds",
            "Time for a request to another server",
            ["destination", "endpoint"],
            buckets=_HTTP_BUCKETS,
            registry=r,
        )
        self.federation_pdus_received = prom.Counter(
            "fcs_federation_pdus_received",
            "PDUs received in /send transactions",
            ["origin", "result"],
            registry=r,
        )
        self.federation_pdus_sent = prom.Counter(
            "fcs_federation_pdus_sent",
            "PDUs delivered to other servers",
            ["destination"],
            registry=r,
        )
        self.federation_edus_sent = prom.Counter(
            "fcs_federation_edus_sent",
            "EDUs delivered to other servers",
            ["destination"],
            registry=r,
        )
        self.federation_backing_off = prom.Gauge(
            "fcs_federation_destination_backing_off",
            "1 while deliveries to a server are failing and being retried",
            ["destination"],
            registry=r,
            multiprocess_mode="max",
        )
        self.agent_runs = prom.Counter(
            "fcs_agent_runs", "Agent runs finished, by outcome", ["agent", "status"], registry=r
        )
        self.agent_approvals = prom.Counter(
            "fcs_agent_approval_requests",
            "Agent runs paused to wait for a human's approval",
            ["agent"],
            registry=r,
        )
        self.agent_duration = prom.Histogram(
            "fcs_agent_run_duration_seconds",
            "Time an agent run spent running (excluding approval waits), per finished run",
            ["agent"],
            buckets=(0.5, 1, 2.5, 5, 10, 20, 30, 60, 120, 300),
            registry=r,
        )
        self.agent_tokens = prom.Counter(
            "fcs_agent_tokens", "Model tokens used by agents", ["agent", "kind"], registry=r
        )

    _NAMES = (
        "info",
        "http_requests",
        "http_duration",
        "http_in_flight",
        "events",
        "federation_requests",
        "federation_duration",
        "federation_pdus_received",
        "federation_pdus_sent",
        "federation_edus_sent",
        "federation_backing_off",
        "agent_runs",
        "agent_approvals",
        "agent_duration",
        "agent_tokens",
    )

    def render(self) -> tuple[bytes, str]:
        """The exposition text, and its content type."""
        import prometheus_client as prom
        from prometheus_client import multiprocess

        if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
            registry = prom.CollectorRegistry(support_collectors_without_names=True)
            multiprocess.MultiProcessCollector(registry)  # type: ignore[no-untyped-call]
            return prom.generate_latest(registry), prom.CONTENT_TYPE_LATEST
        assert self.registry is not None
        return prom.generate_latest(self.registry), prom.CONTENT_TYPE_LATEST


class Tracing:
    """The server's tracer, or no-ops when tracing is off."""

    def __init__(self, settings: Settings) -> None:
        config = settings.tracing
        self.enabled = config.enabled
        self.include_agent_content = config.agent_content
        self.provider: Any = None
        self._own_provider = False
        self._tracer: Any = None
        if not self.enabled:
            return
        try:
            from opentelemetry import trace
        except ImportError as exc:  # pragma: no cover - depends on the environment
            raise RuntimeError(
                "tracing.enabled needs OpenTelemetry: install fast-chat-server[tracing]"
            ) from exc
        if config.exporter == "global":
            self.provider = trace.get_tracer_provider()
        else:
            self.provider = self._make_provider(settings)
            self._own_provider = True
        self._tracer = self.provider.get_tracer("fast_chat_server", __version__)

    def use_provider(self, provider: Any) -> None:
        """Trace with ``provider`` (an OpenTelemetry TracerProvider) from now on.

        For hosts that keep their provider out of the global one, and for tests.
        Turns tracing on.
        """
        self.shutdown()
        self.provider = provider
        self._own_provider = False
        self.enabled = True
        self._tracer = provider.get_tracer("fast_chat_server", __version__)

    @staticmethod
    def _make_provider(settings: Settings) -> Any:
        try:
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.trace.export import BatchSpanProcessor, ConsoleSpanExporter
            from opentelemetry.sdk.trace.sampling import ParentBasedTraceIdRatio
        except ImportError as exc:  # pragma: no cover - depends on the environment
            raise RuntimeError(
                "tracing.exporter needs opentelemetry-sdk: install fast-chat-server[tracing]"
            ) from exc
        config = settings.tracing
        provider = TracerProvider(
            resource=Resource.create(
                {
                    "service.name": config.service_name,
                    "service.version": __version__,
                    "matrix.server_name": settings.server_name,
                }
            ),
            sampler=ParentBasedTraceIdRatio(config.sample_ratio),
        )
        exporter: Any
        if config.exporter == "otlp":
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

            # Endpoint and headers come from the standard OTEL_EXPORTER_OTLP_* variables.
            exporter = OTLPSpanExporter()
        else:
            exporter = ConsoleSpanExporter()
        provider.add_span_processor(BatchSpanProcessor(exporter))
        return provider

    @contextlib.contextmanager
    def span(
        self, name: str, attributes: dict[str, Any] | None = None, *, kind: str = "internal"
    ) -> Iterator[Any]:
        """A span around a block (``None`` when tracing is off)."""
        if self._tracer is None:
            yield None
            return
        from opentelemetry.trace import SpanKind

        span_kind = {"server": SpanKind.SERVER, "client": SpanKind.CLIENT}.get(
            kind, SpanKind.INTERNAL
        )
        attrs = {k: v for k, v in (attributes or {}).items() if v is not None}
        with self._tracer.start_as_current_span(name, kind=span_kind, attributes=attrs) as span:
            yield span

    @contextlib.contextmanager
    def server_span(
        self, name: str, headers: dict[str, str], attributes: dict[str, Any] | None = None
    ) -> Iterator[Any]:
        """A server span that continues the caller's trace (``traceparent``)."""
        if self._tracer is None:
            yield None
            return
        from opentelemetry import context, propagate

        token = context.attach(propagate.extract(headers))
        try:
            with self.span(name, attributes, kind="server") as span:
                yield span
        finally:
            context.detach(token)

    def inject(self, headers: dict[str, str]) -> None:
        """Add the current trace context to outgoing request headers."""
        if self._tracer is not None:
            from opentelemetry import propagate

            propagate.inject(headers)

    def agent_capabilities(self) -> list[Any]:
        """Pydantic AI capabilities that trace an agent run (model calls, tools)."""
        if self._tracer is None:
            return []
        from pydantic_ai import InstrumentationSettings
        from pydantic_ai.capabilities import Instrumentation

        return [
            Instrumentation(
                settings=InstrumentationSettings(
                    tracer_provider=self.provider,
                    include_content=self.include_agent_content,
                    include_binary_content=self.include_agent_content,
                )
            )
        ]

    def shutdown(self) -> None:
        if self._own_provider and self.provider is not None:
            self.provider.shutdown()


class ObservabilityMiddleware:
    """Times every request of one sub-app, and traces it.

    Routes are labelled by their template (``/v3/rooms/{room_id}/send/...``), so
    room and user IDs never become metric labels.
    """

    def __init__(self, app: ASGIApp, *, api: str, metrics: Metrics, tracing: Tracing) -> None:
        self.app = app
        self.api = api
        self.metrics = metrics
        self.tracing = tracing

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not (self.metrics.enabled or self.tracing.enabled):
            await self.app(scope, receive, send)
            return
        method = scope["method"]
        status = 500
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope["headers"]}

        async def send_wrapper(message: Message) -> None:
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
            await send(message)

        in_flight = self.metrics.http_in_flight.labels(self.api)
        in_flight.inc()
        start = time.perf_counter()
        with self.tracing.server_span(
            f"{method} {self.api}", headers, {"http.request.method": method, "fcs.api": self.api}
        ) as span:
            try:
                await self.app(scope, receive, send_wrapper)
            finally:
                in_flight.dec()
                route = scope.get("route")
                template = getattr(route, "path", None) or "unmatched"
                self.metrics.http_requests.labels(self.api, method, template, str(status)).inc()
                self.metrics.http_duration.labels(self.api, method, template).observe(
                    time.perf_counter() - start
                )
                if span is not None:
                    span.update_name(f"{method} {self.api}{template}")
                    span.set_attribute("http.route", template)
                    span.set_attribute("http.response.status_code", status)
                    if status >= 500:
                        from opentelemetry.trace import Status, StatusCode

                        span.set_status(Status(StatusCode.ERROR))
