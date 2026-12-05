"""Prometheus metrics and OpenTelemetry traces, on one server and across two."""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("prometheus_client")
pytest.importorskip("opentelemetry.sdk")

from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)
from prometheus_client.parser import text_string_to_metric_families

from fast_chat_server.testing.harness import (
    FederationNetwork,
    MatrixTestClient,
    TestHomeserver,
)
from tests.integration.conftest import ENG, SALES
from tests.integration.test_federation import joined_pair

METRICS = {"enabled": True}


async def scrape(client: MatrixTestClient, token: str | None = None) -> tuple[int, str]:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    resp = await client.http.get("/_fcs/metrics", headers=headers)
    return resp.status_code, resp.text


def sample(text: str, name: str, **labels: str) -> float:
    """The value of one sample (0 when it doesn't exist)."""
    total = 0.0
    for family in text_string_to_metric_families(text):
        for s in family.samples:
            if s.name == name and all(s.labels.get(k) == v for k, v in labels.items()):
                total += s.value
    return total


async def test_metrics(tmp_path: Any) -> None:
    async with TestHomeserver(
        database_url=f"sqlite+aiosqlite:///{tmp_path}/m.db", metrics=METRICS
    ) as hs:
        alice = await hs.login("alice")
        room = await alice.create_room(name="Metrics")
        for i in range(3):
            await alice.send(room, f"m{i}")
        with pytest.raises(Exception):  # noqa: B017 - any 404
            await alice.get("/v3/no/such/endpoint")

        status, text = await scrape(alice)
        assert status == 200
        send = "/v3/rooms/{room_id}/send/{event_type}/{txn_id}"
        assert sample(text, "fcs_http_requests_total", api="client", route=send, status="200") == 3
        assert sample(text, "fcs_http_request_duration_seconds_count", route=send) == 3
        assert sample(text, "fcs_http_requests_total", route="unmatched", status="404") == 1
        assert (
            sample(text, "fcs_events_persisted_total", source="local", type="m.room.message") == 3
        )
        assert sample(text, "fcs_events_persisted_total", source="local", type="m.room.create") == 1
        assert sample(text, "fcs_info", server_name=hs.server_name) == 1
        # IDs never become labels.
        assert room not in text and alice.user_id not in text


async def test_metrics_token(tmp_path: Any) -> None:
    async with TestHomeserver(
        database_url=f"sqlite+aiosqlite:///{tmp_path}/t.db",
        metrics={"enabled": True, "bearer_token": "s3cret"},
    ) as hs:
        anon = hs.anonymous()
        assert (await scrape(anon))[0] == 401
        assert (await scrape(anon, "wrong"))[0] == 401
        assert (await scrape(anon, "s3cret"))[0] == 200


async def test_metrics_off_by_default(hs: TestHomeserver) -> None:
    resp = await hs.anonymous().http.get("/_fcs/metrics")
    assert resp.status_code == 404


def spans_named(spans: list[ReadableSpan], prefix: str) -> list[ReadableSpan]:
    return [s for s in spans if s.name.startswith(prefix)]


async def test_trace_crosses_servers(tmp_path: Any) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    net = FederationNetwork()
    eng = net.homeserver(ENG, database_url=f"sqlite+aiosqlite:///{tmp_path}/e.db", metrics=METRICS)
    sales = net.homeserver(
        SALES,
        database_url=f"sqlite+aiosqlite:///{tmp_path}/s.db",
        auth={"gitlab": {"allowed_groups": ["sales"]}},
        metrics=METRICS,
    )
    async with eng, sales:
        for hs in (eng, sales):
            hs.server.tracing.use_provider(provider)
        alice, carol, room = await joined_pair(net, eng, sales, name="Traced")
        exporter.clear()
        await alice.send(room, "follow me")
        await net.settle()

        spans = list(exporter.get_finished_spans())
        (sent,) = spans_named(spans, "PUT client/v3/rooms/{room_id}/send")
        (outgoing,) = spans_named(spans, "federation PUT /_matrix/federation/v1/send")
        (incoming,) = spans_named(spans, "PUT federation/v1/send/{txn_id}")
        (handled,) = spans_named(spans, "federation.handle_pdu")
        assert sent.resource is not None
        # One trace: the delivery runs in the background, so it starts a new trace
        # on eng, which then continues on sales through the traceparent header.
        assert incoming.context.trace_id == outgoing.context.trace_id
        assert incoming.parent is not None and incoming.parent.span_id == outgoing.context.span_id
        assert handled.parent is not None and handled.parent.span_id == incoming.context.span_id
        assert handled.attributes is not None and handled.attributes["matrix.origin"] == ENG
        assert incoming.attributes is not None
        assert incoming.attributes["http.route"] == "/v1/send/{txn_id}"

        _, eng_text = await scrape(alice)
        _, sales_text = await scrape(carol)
        assert sample(eng_text, "fcs_federation_pdus_sent_total", destination=SALES) >= 1
        assert (
            sample(
                eng_text,
                "fcs_federation_outgoing_requests_total",
                destination=SALES,
                endpoint="/_matrix/federation/v1/send",
                result="200",
            )
            >= 1
        )
        assert (
            sample(sales_text, "fcs_federation_pdus_received_total", origin=ENG, result="accepted")
            >= 1
        )
        assert (
            sample(
                sales_text, "fcs_events_persisted_total", source="federation", type="m.room.message"
            )
            == 1
        )

        # A failing destination shows up, and clears once delivery works again.
        net.partition(SALES)
        await alice.send(room, "lost for now")
        await net.settle()
        _, eng_text = await scrape(alice)
        assert sample(eng_text, "fcs_federation_destination_backing_off", destination=SALES) == 1
        net.heal(SALES)
        await net.settle()
        _, eng_text = await scrape(alice)
        assert sample(eng_text, "fcs_federation_destination_backing_off", destination=SALES) == 0


async def test_agent_metrics_and_spans(tmp_path: Any) -> None:
    pytest.importorskip("pydantic_ai")
    from pydantic_ai.messages import ModelResponse, TextPart
    from pydantic_ai.models.function import FunctionModel

    from fast_chat_server.agents import MatrixAgent

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    bot = MatrixAgent(
        localpart="helper",
        model=FunctionModel(lambda messages, info: ModelResponse(parts=[TextPart("on it")])),
    )
    async with TestHomeserver(
        database_url=f"sqlite+aiosqlite:///{tmp_path}/a.db", metrics=METRICS, agents=[bot]
    ) as hs:
        hs.server.tracing.use_provider(provider)
        alice = await hs.login("alice")
        room = await alice.create_room(name="Help", invite=[bot.user_id])
        await hs.agents_idle()
        await alice.send(room, "helper: secret plans please")
        await hs.agents_idle()

        _, text = await scrape(alice)
        assert sample(text, "fcs_agent_runs_total", agent=bot.user_id, status="done") == 1
        assert sample(text, "fcs_agent_run_duration_seconds_count", agent=bot.user_id) == 1
        assert sample(text, "fcs_agent_tokens_total", agent=bot.user_id, kind="input") > 0

        agent_spans = [s for s in exporter.get_finished_spans() if "helper" in s.name]
        assert agent_spans, [s.name for s in exporter.get_finished_spans()]
        # Message content stays out of traces unless tracing.agent_content is on.
        for span in exporter.get_finished_spans():
            assert "secret plans" not in str(dict(span.attributes or {}))


async def test_event_counter_skips_rejected_and_duplicate_events(tmp_path: Any) -> None:
    """#36: fcs_events_persisted_total counts accepted federated events only, and
    backfilled events only when they are new."""
    from fast_chat_server.core.room_versions import get_room_version
    from fast_chat_server.services.events import load_event_json
    from tests.integration.test_federation_fixes import forge, send_txn

    net = FederationNetwork()
    eng = net.homeserver(ENG, database_url=f"sqlite+aiosqlite:///{tmp_path}/e.db", metrics=METRICS)
    sales = net.homeserver(
        SALES,
        database_url=f"sqlite+aiosqlite:///{tmp_path}/s.db",
        auth={"gitlab": {"allowed_groups": ["sales"]}},
    )
    async with eng, sales:
        alice, carol, room = await joined_pair(net, eng, sales)
        # Carol (power 0) may not rename the room: eng rejects the event.
        pdu, _ = await forge(
            sales, room, carol.user_id, {"name": "mine now"}, type="m.room.name", state_key=""
        )
        response = await send_txn(sales, ENG, "t36", [pdu], [])
        assert "error" in next(iter(response["pdus"].values()))
        await carol.send(room, "accepted")
        await net.settle()

        _, text = await scrape(alice)
        fed = {"source": "federation"}
        assert sample(text, "fcs_events_persisted_total", type="m.room.name", **fed) == 0
        assert sample(text, "fcs_events_persisted_total", type="m.room.message", **fed) == 1

        # Backfilling an event we already have doesn't count it again.
        message = await alice.send(room, "already here")
        async with eng.server.transaction() as session:
            row = await eng.server.events.get_events(session, [message])
            event = load_event_json(row[message].json, message)
            await eng.server.federation.backfill._store_one(
                session, event, get_room_version("11"), -1
            )
        _, text = await scrape(alice)
        assert sample(text, "fcs_events_persisted_total", source="backfill") == 0
