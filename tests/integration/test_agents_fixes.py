"""Regression tests for agent bugs #29-#35."""

from __future__ import annotations

import asyncio
import os
import time
from typing import Any

import pytest

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

pytest.importorskip("pydantic_ai")

from pydantic_ai import RunContext
from pydantic_ai.messages import (
    ModelMessage,
    ModelRequest,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import select

from fast_chat_server.agents import AgentContext, MatrixAgent, on
from fast_chat_server.storage.models import AgentPendingApproval, AgentRun
from fast_chat_server.testing.harness import FederationNetwork, MatrixTestClient, TestHomeserver
from tests.conftest import reset_postgres
from tests.integration.conftest import ENG, SALES
from tests.integration.test_agents import BOT, agent_messages, echo_model
from tests.integration.test_observability import METRICS, sample, scrape


@pytest.fixture(autouse=True)
async def fresh_database(database_url: str) -> None:
    if database_url.startswith("postgresql"):
        await reset_postgres(database_url)


def tool_agent(
    restarted: list[str],
    *,
    gate: asyncio.Event | None = None,
    instructions_seen: list[str] | None = None,
    approval_power_level: int = 100,
) -> MatrixAgent[None]:
    """An agent whose model calls restart_service (needs approval), then reports."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if instructions_seen is not None:
            instructions_seen.append(info.instructions or "")
        last = messages[-1]
        if isinstance(last, ModelRequest):
            for part in last.parts:
                if isinstance(part, ToolReturnPart):
                    return ModelResponse(parts=[TextPart(f"result: {part.content}")])
        return ModelResponse(parts=[ToolCallPart("restart_service", {"name": "api"})])

    ops: MatrixAgent[None] = MatrixAgent(
        localpart="helper",
        model=FunctionModel(respond),
        approval_power_level=approval_power_level,
    )

    @ops.tool(requires_approval=True)
    async def restart_service(ctx: RunContext[AgentContext[None]], name: str) -> str:
        """Restart a service."""
        if gate is not None:
            await gate.wait()
        restarted.append(name)
        return f"{name} restarted"

    return ops


def reaction(event_id: str, key: str = "✅") -> dict[str, Any]:
    return {"m.relates_to": {"rel_type": "m.annotation", "event_id": event_id, "key": key}}


async def approval_request(hs: TestHomeserver, client: MatrixTestClient, room: str) -> str:
    await hs.agents_idle()
    requests = [
        e
        for e in agent_messages(await client.messages(room))
        if "fcs.agent.approval_request" in e["content"]
    ]
    assert len(requests) == 1, requests
    return str(requests[0]["event_id"])


async def runs(hs: TestHomeserver) -> list[AgentRun]:
    async with hs.server.db.read() as session:
        return list((await session.execute(select(AgentRun))).scalars())


async def pending_approvals(hs: TestHomeserver) -> list[str]:
    async with hs.server.db.read() as session:
        rows = await session.execute(select(AgentPendingApproval.approval_event_id))
        return list(rows.scalars())


async def test_event_trigger_is_shown_after_an_unanswered_message(database_url: str) -> None:
    """#29: an on.event trigger reaches the model even when the history ends with a
    message nobody answered."""
    watcher = MatrixAgent(
        localpart="helper", model=echo_model(), triggers=[on.event("m.room.topic")]
    )
    async with TestHomeserver(database_url=database_url, agents=[watcher]) as hs:
        alice = await hs.login("alice")
        dm = await alice.create_room(invite=[BOT], is_direct=True)
        await hs.agents_idle()
        await alice.send(dm, "a message the agent doesn't answer")
        await hs.agents_idle()
        assert agent_messages(await alice.messages(dm)) == []

        await alice.put(f"/v3/rooms/{dm}/state/m.room.topic", {"topic": "incident 42"})
        await hs.agents_idle()
        [reply] = agent_messages(await alice.messages(dm))
        assert "Event received" in reply["content"]["body"]
        assert "incident 42" in reply["content"]["body"]


async def test_unsent_approval_request_fails_the_run(database_url: str) -> None:
    """#30: if the approval request can't be sent, the run fails instead of waiting
    for an approval nobody can give."""
    async with TestHomeserver(database_url=database_url, agents=[tool_agent([])]) as hs:
        runtime = hs.server.agents
        real_send = runtime._send

        async def failing_send(*args: Any, **kw: Any) -> str:
            if "fcs.agent.approval_request" in (kw.get("extra") or {}):
                return ""  # what _send returns when sending fails
            return str(await real_send(*args, **kw))

        runtime._send = failing_send
        alice = await hs.login("alice")
        room = await alice.create_room(invite=[BOT])
        await hs.agents_idle()
        await alice.send(room, "helper restart the api")
        await hs.agents_idle()
        assert await pending_approvals(hs) == []
        [run] = await runs(hs)
        assert run.status == "error" and "approval" in (run.error or "")


async def test_resumed_run_cancelled_at_shutdown_can_be_approved_again(
    database_url: str,
) -> None:
    """#31: cancelling a resumed run puts its approval back."""
    restarted: list[str] = []
    gate = asyncio.Event()
    async with TestHomeserver(
        database_url=database_url, agents=[tool_agent(restarted, gate=gate)]
    ) as hs:
        alice = await hs.login("alice")
        room = await alice.create_room(invite=[BOT])
        await hs.agents_idle()
        await alice.send(room, "helper restart the api")
        request = await approval_request(hs, alice, room)

        await alice.send(room, reaction(request), "m.reaction")
        runtime = hs.server.agents
        for _ in range(100):  # until the resumed run is waiting in the tool
            if not await pending_approvals(hs):
                break
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        tasks = [t for t in runtime._tasks if not t.done()]
        assert tasks
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

        assert await pending_approvals(hs) == [request]
        [run] = await runs(hs)
        assert run.status == "awaiting_approval"

        gate.set()
        await alice.send(room, reaction(request, "👍"), "m.reaction")
        await hs.agents_idle()
        assert restarted == ["api"]
        [run] = await runs(hs)
        assert run.status == "done"


async def test_interrupted_runs_are_failed_at_startup(database_url: str) -> None:
    """#31: a run left "running" by a crash is marked failed when the server starts."""
    first = TestHomeserver(database_url=database_url, agents=[tool_agent([])])
    async with first as hs, hs.server.transaction() as session:
        for run_id, created in (("old", 1), ("new", int(time.time() * 1000))):
            session.add(
                AgentRun(
                    run_id=run_id,
                    agent_user_id=BOT,
                    room_id="!r:x",
                    trigger_event_id="$e",
                    requester="@alice:x",
                    status="running",
                    created_ts=created,
                )
            )
    async with TestHomeserver(database_url=database_url, agents=[tool_agent([])]) as hs:
        by_id = {r.run_id: r for r in await runs(hs)}
        assert by_id["old"].status == "error" and by_id["old"].error == "interrupted"
        # Recent: possibly another worker's live run.
        assert by_id["new"].status == "running"


async def test_resumed_run_keeps_its_instructions(database_url: str) -> None:
    """#32: the continued run gets the same per-run instructions. (pydantic-ai 2.78
    already carries them over from the message history; the runtime passes them
    explicitly so it doesn't depend on that.)"""
    seen: list[str] = []
    agent = tool_agent([], instructions_seen=seen)
    async with TestHomeserver(database_url=database_url, agents=[agent]) as hs:
        alice = await hs.login("alice")
        room = await alice.create_room(name="Ops room", invite=[BOT])
        await hs.agents_idle()
        await alice.send(room, "helper restart the api")
        request = await approval_request(hs, alice, room)
        await alice.send(room, reaction(request), "m.reaction")
        await hs.agents_idle()
        assert len(seen) == 2
        assert '"Ops room"' in seen[0] and alice.user_id in seen[0]
        assert seen[1] == seen[0]


async def test_remote_users_cannot_approve(tmp_path: Any) -> None:
    """#33: with trust_remote_users=False, a remote user's approval is ignored, even
    with enough power."""
    restarted: list[str] = []
    net = FederationNetwork()
    eng = net.homeserver(
        ENG,
        database_url=f"sqlite+aiosqlite:///{tmp_path}/e.db",
        agents=[tool_agent(restarted, approval_power_level=0)],
    )
    sales = net.homeserver(
        SALES,
        database_url=f"sqlite+aiosqlite:///{tmp_path}/s.db",
        auth={"gitlab": {"allowed_groups": ["sales"]}},
    )
    async with eng, sales:
        alice = await eng.login("alice")
        carol = await sales.login("carol")
        room = await alice.create_room(invite=[BOT, carol.user_id])
        await net.settle()
        await carol.post(f"/v3/join/{room}")
        await net.settle()
        await alice.send(room, "helper restart the api")
        await net.settle()
        request = await approval_request(eng, alice, room)

        await carol.send(room, reaction(request), "m.reaction")
        await net.settle()
        assert restarted == []
        assert await pending_approvals(eng) == [request]

        await alice.send(room, reaction(request), "m.reaction")
        await net.settle()
        assert restarted == ["api"]


async def test_plain_thread_message_is_not_an_approval(database_url: str) -> None:
    """#34: "yes" typed in the approval's thread (whose fallback reply points at the
    approval request) doesn't approve it."""
    restarted: list[str] = []
    async with TestHomeserver(database_url=database_url, agents=[tool_agent(restarted)]) as hs:
        alice = await hs.login("alice")
        bob = await hs.login("bob")
        room = await alice.create_room(invite=[BOT, bob.user_id])
        await bob.post(f"/v3/rooms/{room}/join")
        await hs.agents_idle()
        trigger = await alice.send(room, "helper restart the api")
        request = await approval_request(hs, alice, room)

        await alice.send(
            room,
            {
                "msgtype": "m.text",
                "body": "yes",
                "m.relates_to": {
                    "rel_type": "m.thread",
                    "event_id": trigger,
                    "is_falling_back": True,
                    "m.in_reply_to": {"event_id": request},
                },
            },
        )
        await hs.agents_idle()
        assert restarted == []
        assert await pending_approvals(hs) == [request]

        # A real reply in the thread still works.
        await alice.send(
            room,
            {
                "msgtype": "m.text",
                "body": "yes",
                "m.relates_to": {
                    "rel_type": "m.thread",
                    "event_id": trigger,
                    "is_falling_back": False,
                    "m.in_reply_to": {"event_id": request},
                },
            },
        )
        await hs.agents_idle()
        assert restarted == ["api"]


async def test_approval_runs_are_counted_once_without_the_wait(tmp_path: Any) -> None:
    """#35: a run that waited for approval counts once, by its final status, and its
    duration leaves out the human's wait."""
    async with TestHomeserver(
        database_url=f"sqlite+aiosqlite:///{tmp_path}/m.db",
        metrics=METRICS,
        agents=[tool_agent([])],
    ) as hs:
        alice = await hs.login("alice")
        room = await alice.create_room(invite=[BOT])
        await hs.agents_idle()
        await alice.send(room, "helper restart the api")
        request = await approval_request(hs, alice, room)
        await asyncio.sleep(1.2)  # the human takes a while
        await alice.send(room, reaction(request), "m.reaction")
        await hs.agents_idle()

        _, text = await scrape(alice)
        assert sample(text, "fcs_agent_runs_total", agent=BOT) == 1
        assert sample(text, "fcs_agent_runs_total", agent=BOT, status="done") == 1
        assert sample(text, "fcs_agent_approval_requests_total", agent=BOT) == 1
        assert sample(text, "fcs_agent_run_duration_seconds_count", agent=BOT) == 1
        assert sample(text, "fcs_agent_run_duration_seconds_sum", agent=BOT) < 1.0
        [run] = await runs(hs)
        assert 0 < run.active_ms < 1000
