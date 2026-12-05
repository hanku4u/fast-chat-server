# Metrics and tracing

This document covers `src/fast_chat_server/observability.py` (Prometheus metrics,
OpenTelemetry tracing, the request middleware) and
`src/fast_chat_server/api/metrics.py` (the scrape endpoint). It is written for
developers adding instrumentation and for operators running the server.

Both features are off by default. When off, every metric and span call is a
no-op, and neither `prometheus_client` nor OpenTelemetry is imported.

## Enabling

| Feature | Extra | Setting |
|---|---|---|
| Metrics | `fast-chat-server[metrics]` (`prometheus-client>=0.20`) | `FCS_METRICS__ENABLED=true` |
| Tracing | `fast-chat-server[tracing]` (`opentelemetry-api`, `-sdk`, `-exporter-otlp-proto-http`, all `>=1.25`) | `FCS_TRACING__ENABLED=true` |

Both extras are part of `fast-chat-server[all]`. If a feature is enabled but its
package is missing, `MatrixServer(...)` raises `RuntimeError` naming the extra to
install.

## Settings

Defined in `settings.py` and nested under `Settings.metrics` and
`Settings.tracing`. Environment variables use the `FCS_` prefix and `__` as the
nesting delimiter.

`MetricsSettings`:

| Field | Default | Environment variable | Meaning |
|---|---|---|---|
| `enabled` | `False` | `FCS_METRICS__ENABLED` | Create metrics and serve the endpoint |
| `path` | `/_fcs/metrics` | `FCS_METRICS__PATH` | Scrape path on the host app's root |
| `bearer_token` | `None` | `FCS_METRICS__BEARER_TOKEN` | If set, scrapes must send `Authorization: Bearer <token>` |

`TracingSettings`:

| Field | Default | Environment variable | Meaning |
|---|---|---|---|
| `enabled` | `False` | `FCS_TRACING__ENABLED` | Create a tracer |
| `exporter` | `global` | `FCS_TRACING__EXPORTER` | `global`, `otlp` or `console` |
| `service_name` | `fast-chat-server` | `FCS_TRACING__SERVICE_NAME` | `service.name` resource attribute (own provider only) |
| `sample_ratio` | `1.0` (0.0 to 1.0) | `FCS_TRACING__SAMPLE_RATIO` | Parent-based trace ID ratio sampling (own provider only) |
| `agent_content` | `False` | `FCS_TRACING__AGENT_CONTENT` | Put prompts and model replies on agent spans |

## Metrics

### Registry

`Metrics` (one per `MatrixServer`, `server.metrics`) creates its own
`prometheus_client.CollectorRegistry`, not the global default registry, so
several servers can share a process (as the federation tests do) without name
clashes. Consequently, metrics registered by the host app on the default
registry are not served on this endpoint, and these metrics do not appear on a
host's own `/metrics` endpoint that serves the default registry.

When disabled, `registry` is `None` and every attribute listed in
`Metrics._NAMES` is a `_Noop` whose `labels()`, `inc()`, `dec()`, `set()` and
`observe()` do nothing. Code can therefore call `server.metrics.x.labels(...).inc()`
unconditionally. When adding a metric, add its attribute to `_NAMES` too.

### Metric reference

Counters are declared without the `_total` suffix; `prometheus_client` adds it
in the exposition. Histograms expose `_bucket`, `_sum` and `_count`. Outside
multiprocess mode, `prometheus_client` also exposes `_created` samples for
counters and histograms.

| Exposed name | Type | Labels | Attribute |
|---|---|---|---|
| `fcs_info` | gauge (always 1) | `server_name`, `version` | `info` |
| `fcs_http_requests_total` | counter | `api`, `method`, `route`, `status` | `http_requests` |
| `fcs_http_request_duration_seconds` | histogram | `api`, `method`, `route` | `http_duration` |
| `fcs_http_requests_in_flight` | gauge | `api` | `http_in_flight` |
| `fcs_events_persisted_total` | counter | `source`, `type` | `events` |
| `fcs_federation_outgoing_requests_total` | counter | `destination`, `endpoint`, `result` | `federation_requests` |
| `fcs_federation_outgoing_request_duration_seconds` | histogram | `destination`, `endpoint` | `federation_duration` |
| `fcs_federation_pdus_received_total` | counter | `origin`, `result` | `federation_pdus_received` |
| `fcs_federation_pdus_sent_total` | counter | `destination` | `federation_pdus_sent` |
| `fcs_federation_edus_sent_total` | counter | `destination` | `federation_edus_sent` |
| `fcs_federation_destination_backing_off` | gauge | `destination` | `federation_backing_off` |
| `fcs_agent_runs_total` | counter | `agent`, `status` | `agent_runs` |
| `fcs_agent_approval_requests_total` | counter | `agent` | `agent_approvals` |
| `fcs_agent_run_duration_seconds` | histogram | `agent` | `agent_duration` |
| `fcs_agent_tokens_total` | counter | `agent`, `kind` | `agent_tokens` |

HTTP and federation duration histograms use buckets 5 ms to 60 s
(`_HTTP_BUCKETS`). The agent duration histogram uses 0.5 s to 300 s.

### Label values and where each metric is recorded

| Metric | Recorded in | Label values |
|---|---|---|
| `fcs_info` | `Metrics.__init__` | `server_name` from settings, `version` = package version |
| `fcs_http_*` | `ObservabilityMiddleware` | see [the middleware](#observabilitymiddleware) |
| `fcs_events_persisted_total` | `services/events.py` (`create_event`: `local`; `persist_federated`: `federation`), `federation/backfill.py` (`_store_one`: `backfill`) | `type`: one of `m.room.message`, `m.room.member`, `m.reaction`, `m.room.redaction`, `m.room.encrypted`, `m.room.create`, `m.room.power_levels`, `m.room.name`, `m.room.topic`, else `other_state` or `other` (`event_type_label`) |
| `fcs_federation_outgoing_*` | `federation/client.py` (every signed or unsigned request to another server) | `endpoint`: the first four path segments (`endpoint_label`, e.g. `/_matrix/federation/v1/send`); `result`: the HTTP status code as a string, or `error` if no response was received |
| `fcs_federation_pdus_received_total` | `api/federation/server.py` (`/send` transactions) | `result`: `accepted` or `rejected` (`PduError`/`SignatureError`). PDUs for rooms the server is not in, or that an admin shut down (`accepts_pdus_for`), are dropped without being counted |
| `fcs_federation_pdus_sent_total`, `fcs_federation_edus_sent_total` | `federation/outbound.py`, after a successful `/send` transaction | |
| `fcs_federation_destination_backing_off` | `federation/outbound.py` | 1 after a failed transaction, 0 after a successful one |
| `fcs_agent_*` | `agents/runtime.py`, `_finish_run` | `agent`: the agent's user ID; `status`: `done` or `error`; `kind`: `input` or `output` |

Notes on counting:

- `federation` counts events stored in the DAG and accepted: not outliers, and
  not rejected or soft-failed (those are stored but never shown to clients).
- `backfill` counts newly stored events that passed their auth checks; events
  already stored are not counted again.
- An agent run counts once in `fcs_agent_runs_total`, with its final status.
  Each pause for approval counts in `fcs_agent_approval_requests_total`. The
  duration histogram is observed once per finished run with the time it spent
  running (`agent_runs.active_ms`), without the time a human took to approve.

Cardinality: room IDs and ordinary user IDs never appear in labels (the tests
assert this). `destination` and `origin` grow with the number of federated
servers, and `agent` with the number of agents. `route` is bounded by the route
templates plus `unmatched`.

### Multiprocess mode

With several worker processes, set `PROMETHEUS_MULTIPROC_DIR` to a shared, empty,
writable directory before the workers start. `prometheus_client` then stores
values in files there, and `Metrics.render()` builds a fresh registry with a
`MultiProcessCollector`, so any worker answering a scrape returns the totals of
all workers. The per-server registry is not used for rendering in this mode.

Gauge aggregation across processes (`multiprocess_mode`):

| Gauge | Mode |
|---|---|
| `fcs_info` | `max` |
| `fcs_http_requests_in_flight` | `livesum` |
| `fcs_federation_destination_backing_off` | `max` |

Operational notes, from how `prometheus_client` multiprocess mode works rather
than from this project's code: empty the directory on deploy, and call
`prometheus_client.multiprocess.mark_process_dead(pid)` when a worker exits (for
example in a Gunicorn `child_exit` hook); the server does not do this itself.
Because `backing_off` uses `max`, a destination stays at 1 as long as any
worker's last observation was a failure.

## The metrics endpoint

`MetricsEndpoint` (`api/metrics.py`) is a bare ASGI app. `MatrixServer._routes()`
in `app.py` appends it as a Starlette `Route(settings.metrics.path, ...)` next to
the sub-app mounts, only when metrics are enabled. Consequences:

- It is served on the **host app's root**, not under `client_prefix`: with
  `client_prefix="/chat"` it is still `/_fcs/metrics`. With `install()`, it is
  placed ahead of the host's own routes.
- It matches the exact path only.
- When metrics are disabled, the route does not exist (the host returns 404).
- It is outside the sub-apps, so `ObservabilityMiddleware` does not see scrapes:
  they are neither counted nor traced.

Behaviour:

| Request | Response |
|---|---|
| Method other than `GET`/`HEAD` | 405 |
| `bearer_token` set and the `Authorization` header is not exactly `Bearer <token>` (compared with `hmac.compare_digest`) | 401 with `WWW-Authenticate: Bearer` |
| Otherwise | 200, Prometheus text format (`CONTENT_TYPE_LATEST`) |

Without a token, anyone who can reach the path can read the metrics. Either set
`bearer_token` or block the path at the reverse proxy.

### Example scrape configuration

```yaml
scrape_configs:
  - job_name: fast-chat-server
    scheme: https
    metrics_path: /_fcs/metrics
    authorization:
      type: Bearer
      credentials_file: /etc/prometheus/fcs-metrics-token
    static_configs:
      - targets: ["eng.corp.example"]
```

With several workers behind one address and multiprocess mode on, scraping
through the load balancer is enough; each scrape returns the totals.

### Alert ideas

These use only the series listed above. Thresholds are starting points.

```yaml
groups:
  - name: fast-chat-server
    rules:
      - alert: FcsHighErrorRate
        expr: |
          sum by (api) (rate(fcs_http_requests_total{status=~"5.."}[5m]))
            / sum by (api) (rate(fcs_http_requests_total[5m])) > 0.05
        for: 10m
      - alert: FcsSlowClientApi
        expr: |
          histogram_quantile(0.95, sum by (le, route) (
            rate(fcs_http_request_duration_seconds_bucket{api="client", route!~".*/sync"}[5m]))) > 2
        for: 10m
      - alert: FcsFederationDestinationDown
        expr: fcs_federation_destination_backing_off == 1
        for: 15m
      - alert: FcsFederationRejectingPdus
        expr: sum by (origin) (rate(fcs_federation_pdus_received_total{result="rejected"}[15m])) > 0
        for: 15m
      - alert: FcsAgentErrors
        expr: sum by (agent) (increase(fcs_agent_runs_total{status="error"}[15m])) > 3
      - alert: FcsAgentTokenBurn
        expr: sum by (agent) (increase(fcs_agent_tokens_total[1h])) > 2e6
```

Exclude `/sync` from latency alerts: long-polls are held open up to the client's
timeout by design, and they also keep `fcs_http_requests_in_flight{api="client"}`
high. The client route template for sync is `/v3/sync`.

## `ObservabilityMiddleware`

`MatrixServer._subapp()` adds the middleware to every sub-app with its `api`
name: `well_known`, `client`, `media` (legacy `/_matrix/media` paths), `fcs`,
`admin`, and, when federation is not disabled, `keys` and `federation`. Media
endpoints under `/_matrix/client` count as `client`. Where CORS is configured,
the CORS middleware is added afterwards and so runs outside it.

For each HTTP request, when metrics or tracing are enabled:

1. Increments `fcs_http_requests_in_flight{api}` (decremented when the request
   finishes, so open `/sync` long-polls are included).
2. Opens a server span (see [Tracing](#tracing)) named `"{METHOD} {api}"` with
   `http.request.method` and `fcs.api`.
3. Runs the sub-app, recording the response status from `http.response.start`.
   The status stays 500 if the app raises before starting a response.
4. Reads the matched route from `scope["route"]` (set by FastAPI routing) and uses
   its path template, relative to the sub-app mount, e.g.
   `/v3/rooms/{room_id}/send/{event_type}/{txn_id}`. Requests that match no
   route get `route="unmatched"`.
5. Records `fcs_http_requests_total` and `fcs_http_request_duration_seconds`,
   renames the span to `"{METHOD} {api}{template}"` (e.g.
   `PUT client/v3/rooms/{room_id}/send/{event_type}/{txn_id}`), and sets
   `http.route` and `http.response.status_code`. A status of 500 or more marks
   the span as an error.

Non-HTTP scopes (lifespan, websockets) pass straight through.

## Tracing

### Providers and exporters

`Tracing` (`server.tracing`) picks a tracer provider at construction:

| `exporter` | Provider |
|---|---|
| `global` (default) | `opentelemetry.trace.get_tracer_provider()`: whatever the host app or `opentelemetry-instrument` installed. Spans join the host's traces. If nothing installed a provider, spans are not exported. `service_name` and `sample_ratio` are ignored |
| `otlp` | A new SDK `TracerProvider` with a `BatchSpanProcessor` and the OTLP/HTTP exporter, configured by the standard `OTEL_EXPORTER_OTLP_*` environment variables |
| `console` | Same, with `ConsoleSpanExporter` (prints spans; for development) |

The server's own provider (for `otlp` and `console`) has the resource attributes
`service.name`, `service.version` and `matrix.server_name`, and the sampler
`ParentBasedTraceIdRatio(sample_ratio)`. It does not replace the global provider.
`MatrixServer.shutdown()` calls `Tracing.shutdown()`, which shuts down (and
flushes) only a provider the server created.

`matrix.tracing.use_provider(provider)` switches to a provider you pass, for hosts
that keep theirs out of the global one and for tests. It shuts down any provider
the server created, and **turns tracing on** even if `tracing.enabled` is false.
The tracer name is `fast_chat_server` with the package version.

### API for instrumentation

| Method | Use |
|---|---|
| `span(name, attributes=None, kind="internal")` | Context manager; yields the span, or `None` when tracing is off. `kind` may be `internal`, `server` or `client`. Attributes whose value is `None` are dropped |
| `server_span(name, headers, attributes=None)` | A server span that first attaches the context extracted from `headers` (W3C `traceparent` with the default propagators) |
| `inject(headers)` | Adds the current trace context to an outgoing header dict |
| `agent_capabilities()` | `[pydantic_ai.capabilities.Instrumentation(...)]` using this provider, or `[]` when off |

Always check the yielded span for `None` before setting attributes.

### Spans emitted

| Span name | Kind | Where | Attributes |
|---|---|---|---|
| `{METHOD} {api}{route}` | server | `ObservabilityMiddleware`, every sub-app request | `http.request.method`, `fcs.api`, `http.route`, `http.response.status_code` |
| `sync` | internal | `services/sync.py`, `SyncService.sync` | `matrix.initial`, `matrix.timeout_ms` |
| `federation {METHOD} {endpoint}` | client | `federation/client.py`, each outgoing federation request | `http.request.method`, `server.address`, `http.response.status_code` |
| `federation.handle_pdu` | internal | `federation/inbound.py`, `handle_pdu` | `matrix.origin`, `matrix.event_type` |
| Pydantic AI spans (agent run, model requests, tool calls) | | `agents/runtime.py`, via `agent_capabilities()` | Set by Pydantic AI |

### Propagation across federation

The federation client calls `tracing.inject(headers)` inside its client span, so
each outgoing request carries `traceparent`. On the receiving server, the
federation sub-app's middleware opens its server span with `server_span()`,
continuing that trace; `federation.handle_pdu` is its child. Outbound delivery
runs in a background task, so on the sending server the delivery starts a new
trace rather than continuing the trace of the client request that created the
event (the test documents this).

`server_span()` is used for every sub-app, so a client that sends `traceparent`
(for example a browser instrumented with OpenTelemetry) also has its trace
continued.

### Agent content

Pydantic AI's instrumentation is created with
`include_content` and `include_binary_content` set to `tracing.agent_content`.
With the default (`False`), prompts, replies and tool arguments stay out of
spans. Turn it on only if your trace backend may hold chat content.

## Adding instrumentation

- Metrics: add the metric in `Metrics.__init__`, add its attribute name to
  `_NAMES`, and record it through `server.metrics`. Never use room IDs, user IDs
  of ordinary users, or event IDs as label values.
- Spans: wrap work in `with server.tracing.span("name", {...}):`. For incoming
  requests from other systems, use `server_span()`; for outgoing ones, call
  `inject()` on the request headers.
- Both are no-ops when disabled, so no `if enabled` checks are needed, except
  before using a yielded span.

## Tests

`tests/integration/test_observability.py` (skipped without `prometheus_client`
and `opentelemetry.sdk`) scrapes `/_fcs/metrics` through the test harness and
parses it with `prometheus_client.parser`. Traces are captured with an
`InMemorySpanExporter` installed via `use_provider()`.

| Test | Covers |
|---|---|
| `test_metrics` | Request counts by route template, `unmatched` 404s, local event counts, `fcs_info`, no room or user IDs in the output |
| `test_metrics_token` | 401 without or with a wrong token, 200 with the right one |
| `test_metrics_off_by_default` | 404 when metrics are disabled |
| `test_trace_crosses_servers` | Two federated servers: one trace across the outgoing request, the remote server span and `federation.handle_pdu`; federation metrics; `backing_off` going to 1 during a partition and back to 0 |
| `test_agent_metrics_and_spans` | Agent run, duration and token metrics; agent spans exist; message content absent from spans by default |
| `test_event_counter_skips_rejected_and_duplicate_events` | `fcs_events_persisted_total`: a rejected federated event is not counted; backfilling a stored event does not count it again |

`tests/integration/test_agents_fixes.py::test_approval_runs_are_counted_once_without_the_wait`
covers `fcs_agent_approval_requests_total` and the run counter and duration
for a run that paused for approval.

Multiprocess mode and the `otlp`/`console` exporters are not covered by tests.
