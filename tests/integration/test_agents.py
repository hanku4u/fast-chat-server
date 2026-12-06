"""Agents end to end, with Pydantic AI's FunctionModel standing in for an LLM."""

from __future__ import annotations

import os
import struct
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
    UserPromptPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel

from fast_chat_server.agents import AgentContext, MatrixAgent, on
from fast_chat_server.agents.context import RoomHandle
from fast_chat_server.errors import MatrixError
from fast_chat_server.testing.harness import TestHomeserver
from tests.conftest import reset_postgres

SERVER = "eng.corp.example"


@pytest.fixture(autouse=True)
async def fresh_database(database_url: str) -> None:
    if database_url.startswith("postgresql"):
        await reset_postgres(database_url)


BOT = f"@helper:{SERVER}"


def last_prompt(messages: list[ModelMessage]) -> str:
    for message in reversed(messages):
        if isinstance(message, ModelRequest):
            prompts = [p.content for p in message.parts if isinstance(p, UserPromptPart)]
            if prompts:
                return str(prompts[-1])
    return ""


def echo_model() -> FunctionModel:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(f"echo[{last_prompt(messages)}]")])

    return FunctionModel(respond)


def agent_messages(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in events if e["sender"] == BOT and e["type"] == "m.room.message"]


async def test_mention_in_group_room_replies_in_thread(database_url: str) -> None:
    helper = MatrixAgent(localpart="helper", model=echo_model(), display_name="Helper")
    async with TestHomeserver(database_url=database_url, agents=[helper]) as hs:
        alice = await hs.login("alice")
        bob = await hs.login("bob")
        room = await alice.create_room(name="Team", invite=[bob.user_id, BOT])
        await bob.post(f"/v3/rooms/{room}/join")
        await hs.agents_idle()  # agent auto-joins on invite

        await alice.send(room, "hello everyone")
        await hs.agents_idle()
        assert agent_messages(await alice.messages(room)) == []

        trigger = await alice.send(room, "Helper, what is 2+2?")
        await hs.agents_idle()
        replies = agent_messages(await alice.messages(room))
        assert len(replies) == 1
        content = replies[0]["content"]
        assert content["body"] == "echo[Alice Anders: Helper, what is 2+2?]"
        assert content["m.relates_to"]["rel_type"] == "m.thread"
        assert content["m.relates_to"]["event_id"] == trigger
        assert content["fcs.agent"]["status"] == "done"
        assert content["fcs.agent"]["agent"] == BOT

        # Follow-ups inside the thread see the thread's history.
        await alice.send(
            room,
            {
                "msgtype": "m.text",
                "body": "and Helper, 3+3?",
                "m.relates_to": {"rel_type": "m.thread", "event_id": trigger},
            },
        )
        await hs.agents_idle()
        replies = agent_messages(await alice.messages(room))
        assert len(replies) == 2
        assert replies[1]["content"]["m.relates_to"]["event_id"] == trigger


async def test_direct_message_history_and_command(database_url: str) -> None:
    seen: list[list[ModelMessage]] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        seen.append(messages)
        return ModelResponse(parts=[TextPart(f"you said {last_prompt(messages)}")])

    helper = MatrixAgent(
        localpart="helper",
        model=FunctionModel(respond),
        triggers=[on.direct_message(), on.command("!ask")],
    )
    async with TestHomeserver(database_url=database_url, agents=[helper]) as hs:
        alice = await hs.login("alice")
        dm = await alice.create_room(invite=[BOT], is_direct=True, preset="trusted_private_chat")
        await hs.agents_idle()
        await alice.send(dm, "first")
        await hs.agents_idle()
        await alice.send(dm, "second")
        await hs.agents_idle()
        replies = agent_messages(await alice.messages(dm))
        assert [r["content"]["body"] for r in replies] == [
            "you said Alice Anders: first",
            "you said Alice Anders: second",
        ]
        assert "m.relates_to" not in replies[0]["content"]
        # Second run saw: request, response, request (alternating).
        kinds = [type(m).__name__ for m in seen[1]]
        assert kinds[:3] == ["ModelRequest", "ModelResponse", "ModelRequest"]

        bob = await hs.login("bob")
        room = await alice.create_room(invite=[BOT, bob.user_id])
        await bob.post(f"/v3/rooms/{room}/join")
        await hs.agents_idle()
        await alice.send(room, "!ask what time is it")
        await hs.agents_idle()
        replies = agent_messages(await alice.messages(room))
        assert replies[-1]["content"]["body"] == "you said Alice Anders: what time is it"


async def test_tools_get_context_and_app_deps(database_url: str) -> None:
    calls: list[tuple[str, str, str]] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        last = messages[-1]
        if isinstance(last, ModelRequest) and any(
            isinstance(p, ToolReturnPart) for p in last.parts
        ):
            ret = next(p for p in last.parts if isinstance(p, ToolReturnPart))
            return ModelResponse(parts=[TextPart(f"ticket says: {ret.content}")])
        assert [t.name for t in info.function_tools] == ["lookup_ticket"]
        return ModelResponse(parts=[ToolCallPart("lookup_ticket", {"ticket_id": 7})])

    helper: MatrixAgent[dict[str, str]] = MatrixAgent(
        localpart="helper", model=FunctionModel(respond), deps_factory=lambda ctx: {"db": "tickets"}
    )

    @helper.tool
    async def lookup_ticket(ctx: RunContext[AgentContext[dict[str, str]]], ticket_id: int) -> str:
        """Look up a ticket."""
        calls.append((ctx.deps.sender, ctx.deps.room.room_id, ctx.deps.app["db"]))
        return f"#{ticket_id} is open"

    async with TestHomeserver(database_url=database_url, agents=[helper]) as hs:
        alice = await hs.login("alice")
        dm = await alice.create_room(invite=[BOT], is_direct=True)
        await hs.agents_idle()
        await alice.send(dm, "status of 7?")
        await hs.agents_idle()
        replies = agent_messages(await alice.messages(dm))
        assert replies[-1]["content"]["body"] == "ticket says: #7 is open"
        assert calls == [(alice.user_id, dm, "tickets")]

        listing = await alice.get("/chat/_fcs/v1/agents")
        [entry] = listing["agents"]
        assert entry["user_id"] == BOT
        assert entry["tools"][0]["name"] == "lookup_ticket"
        assert entry["triggers"] == ["mention", "direct message"]


def approval_model() -> FunctionModel:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        last = messages[-1]
        if isinstance(last, ModelRequest):
            for part in last.parts:
                if isinstance(part, ToolReturnPart):
                    if "denied" in str(part.content):
                        return ModelResponse(parts=[TextPart("ok, not restarting")])
                    return ModelResponse(parts=[TextPart(f"result: {part.content}")])
        return ModelResponse(parts=[ToolCallPart("restart_service", {"name": "api"})])

    return FunctionModel(respond)


def make_ops_agent(restarted: list[str]) -> MatrixAgent[None]:
    ops: MatrixAgent[None] = MatrixAgent(
        localpart="helper", model=approval_model(), approval_power_level=100
    )

    @ops.tool(requires_approval=True)
    async def restart_service(ctx: RunContext[AgentContext[None]], name: str) -> str:
        """Restart a service."""
        restarted.append(name)
        return f"{name} restarted"

    return ops


async def test_tool_approval_by_reaction(database_url: str) -> None:
    restarted: list[str] = []
    async with TestHomeserver(database_url=database_url, agents=[make_ops_agent(restarted)]) as hs:
        alice = await hs.login("alice")  # room creator: power 100
        bob = await hs.login("bob")
        room = await alice.create_room(invite=[BOT, bob.user_id])
        await bob.post(f"/v3/rooms/{room}/join")
        await hs.agents_idle()

        await bob.send(room, "helper restart the api please")
        await hs.agents_idle()
        [request] = agent_messages(await alice.messages(room))
        approval = request["content"]["fcs.agent.approval_request"]
        assert approval["tools"][0]["tool_name"] == "restart_service"
        assert approval["tools"][0]["args"] == {"name": "api"}
        assert request["content"]["msgtype"] == "m.notice"
        assert restarted == []

        def react(key: str) -> dict[str, Any]:
            return {
                "m.relates_to": {
                    "rel_type": "m.annotation",
                    "event_id": request["event_id"],
                    "key": key,
                }
            }

        # Bob (power 0) cannot approve.
        await bob.send(room, react("✅"), "m.reaction")
        await hs.agents_idle()
        assert restarted == []

        await alice.send(room, react("✅"), "m.reaction")
        await hs.agents_idle()
        assert restarted == ["api"]
        replies = agent_messages(await alice.messages(room))
        assert replies[-1]["content"]["body"] == "result: api restarted"

        # A second approval of the same request does nothing.
        await alice.send(room, react("👍"), "m.reaction")
        await hs.agents_idle()
        assert restarted == ["api"]


async def test_requester_can_deny(database_url: str) -> None:
    restarted: list[str] = []
    async with TestHomeserver(database_url=database_url, agents=[make_ops_agent(restarted)]) as hs:
        alice = await hs.login("alice")
        bob = await hs.login("bob")
        room = await alice.create_room(invite=[BOT, bob.user_id])
        await bob.post(f"/v3/rooms/{room}/join")
        await hs.agents_idle()
        await bob.send(room, "helper restart the api")
        await hs.agents_idle()
        [request] = agent_messages(await alice.messages(room))
        await bob.send(
            room,
            {
                "msgtype": "m.text",
                "body": "deny",
                "m.relates_to": {"m.in_reply_to": {"event_id": request["event_id"]}},
            },
        )
        await hs.agents_idle()
        assert restarted == []
        replies = agent_messages(await alice.messages(room))
        assert replies[-1]["content"]["body"] == "ok, not restarting"


async def test_failures_are_reported_and_recorded(database_url: str) -> None:
    def boom(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise RuntimeError("model down")

    helper = MatrixAgent(localpart="helper", model=FunctionModel(boom))
    async with TestHomeserver(database_url=database_url, agents=[helper]) as hs:
        alice = await hs.login("alice")
        dm = await alice.create_room(invite=[BOT], is_direct=True)
        await hs.agents_idle()
        await alice.send(dm, "hi")
        await hs.agents_idle()
        [reply] = agent_messages(await alice.messages(dm))
        assert reply["content"]["msgtype"] == "m.notice"
        assert reply["content"]["fcs.agent"]["status"] == "error"

        from sqlalchemy import select

        from fast_chat_server.storage.models import AgentRun

        async with hs.server.db.read() as session:
            [run] = (await session.execute(select(AgentRun))).scalars().all()
        assert run.status == "error" and "model down" in (run.error or "")


async def test_allowed_rooms_and_agent_profile(database_url: str) -> None:
    helper = MatrixAgent(
        localpart="helper",
        model=echo_model(),
        display_name="Helper Bot",
        allowed_rooms=lambda room_id: False,
    )
    async with TestHomeserver(database_url=database_url, agents=[helper]) as hs:
        alice = await hs.login("alice")
        profile = await alice.get(f"/v3/profile/{BOT}")
        assert profile["displayname"] == "Helper Bot"
        dm = await alice.create_room(invite=[BOT], is_direct=True)
        await hs.agents_idle()
        state = await alice.get(f"/v3/rooms/{dm}/state/m.room.member/{BOT}")
        assert state["membership"] == "invite"  # not allowed here: never joined


async def test_answers_carry_their_markdown_as_html(database_url: str) -> None:
    answers = iter(
        [
            "**Done.** Results:\n\n| Job | State |\n|---|---|\n| build | ok |\n\n"
            "<script>alert(1)</script> [docs](https://docs.example) [x](javascript:alert(1))",
            "Just plain text,\non two lines.",
        ]
    )

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart(next(answers))])

    helper = MatrixAgent(localpart="helper", model=FunctionModel(respond))
    async with TestHomeserver(database_url=database_url, agents=[helper]) as hs:
        alice = await hs.login("alice")
        dm = await alice.create_room(invite=[BOT], is_direct=True, preset="trusted_private_chat")
        await hs.agents_idle()
        await alice.send(dm, "status?")
        await hs.agents_idle()
        await alice.send(dm, "and now?")
        await hs.agents_idle()
        formatted, plain = (r["content"] for r in agent_messages(await alice.messages(dm)))

        # The body keeps the Markdown; formatted_body has it rendered, safely.
        assert formatted["body"].startswith("**Done.** Results:")
        assert formatted["format"] == "org.matrix.custom.html"
        html = formatted["formatted_body"]
        assert html.startswith("<p><strong>Done.</strong> Results:</p>\n<table>")
        assert "<td>build</td>" in html
        assert "&lt;script&gt;" in html and "<script" not in html
        assert '<a href="https://docs.example">docs</a>' in html
        assert 'href="javascript' not in html  # left as text, not a link
        # Nothing to format: no formatted_body.
        assert plain["body"] == "Just plain text,\non two lines."
        assert "formatted_body" not in plain and "format" not in plain

        # Tools can send Markdown too (ctx.deps.room.send_markdown).
        await RoomHandle(hs.server, dm, BOT).send_markdown("- one\n- two")
        sent = agent_messages(await alice.messages(dm))[-1]["content"]
        assert sent["formatted_body"] == "<ul>\n<li>one</li>\n<li>two</li>\n</ul>"
        assert sent["msgtype"] == "m.text"


async def test_markdown_can_be_turned_off(database_url: str) -> None:
    helper = MatrixAgent(
        localpart="helper",
        model=FunctionModel(lambda m, i: ModelResponse(parts=[TextPart("**bold**")])),
        markdown=False,
    )
    async with TestHomeserver(database_url=database_url, agents=[helper]) as hs:
        alice = await hs.login("alice")
        dm = await alice.create_room(invite=[BOT], is_direct=True, preset="trusted_private_chat")
        await hs.agents_idle()
        await alice.send(dm, "hi")
        await hs.agents_idle()
        [reply] = agent_messages(await alice.messages(dm))
        assert reply["content"]["body"] == "**bold**"
        assert "formatted_body" not in reply["content"]


def png(width: int, height: int) -> bytes:
    """Just enough of a PNG for its size to be read."""
    ihdr = struct.pack(">II", width, height) + b"\x08\x02\x00\x00\x00"
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\x00" * 4


async def test_tools_send_files_next_to_the_answer(database_url: str) -> None:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if any(isinstance(p, ToolReturnPart) for p in messages[-1].parts):
            return ModelResponse(parts=[TextPart("Here's the report.")])
        return ModelResponse(parts=[ToolCallPart("make_report", {})])

    helper = MatrixAgent(localpart="helper", model=FunctionModel(respond))

    @helper.tool
    async def make_report(ctx: RunContext[AgentContext[None]]) -> str:
        """Write the report."""
        await ctx.deps.send_file("job,state\nbuild,ok\n", "report.csv")
        await ctx.deps.send_file(png(640, 480), "chart.png", caption="Builds this week")
        return "sent report.csv and chart.png"

    async with TestHomeserver(
        database_url=database_url, agents=[helper], media={"max_upload_bytes": 1000}
    ) as hs:
        alice = await hs.login("alice")
        bob = await hs.login("bob")
        room = await alice.create_room(name="Team", invite=[bob.user_id, BOT])
        await bob.post(f"/v3/rooms/{room}/join")
        await hs.agents_idle()
        asked = await alice.send(room, "helper, the weekly report please")
        await hs.agents_idle()

        csv, chart, answer = (e["content"] for e in agent_messages(await alice.messages(room)))
        # All in the thread under the question, files before the answer.
        for content in (csv, chart, answer):
            assert content["m.relates_to"]["rel_type"] == "m.thread"
            assert content["m.relates_to"]["event_id"] == asked
        assert answer["body"] == "Here's the report."

        assert csv["msgtype"] == "m.file"
        assert (csv["body"], csv["filename"]) == ("report.csv", "report.csv")
        assert csv["info"] == {"mimetype": "text/csv; charset=utf-8", "size": 19}
        assert csv["fcs.agent"]["status"] == "file"
        assert csv["fcs.agent"]["agent"] == BOT

        assert chart["msgtype"] == "m.image"
        assert (chart["body"], chart["filename"]) == ("Builds this week", "chart.png")
        assert chart["info"] == {"mimetype": "image/png", "size": 33, "w": 640, "h": 480}

        # Anyone in the room downloads them like any upload.
        server, media_id = csv["url"].removeprefix("mxc://").split("/")
        resp = await bob.http.get(
            f"/chat/_matrix/client/v1/media/download/{server}/{media_id}",
            headers={"Authorization": f"Bearer {bob.token}"},
        )
        assert resp.status_code == 200
        assert resp.content == b"job,state\nbuild,ok\n"
        assert resp.headers["content-type"].startswith("text/csv")

        # Without a relation (the room handle): a plain message; too big: 413.
        handle = RoomHandle(hs.server, room, BOT)
        event_id = await handle.send_file(b"\x00\x01", "data.bin")
        sent = agent_messages(await alice.messages(room))[-1]
        assert sent["event_id"] == event_id
        assert "m.relates_to" not in sent["content"]
        assert sent["content"]["info"]["mimetype"] == "application/octet-stream"
        with pytest.raises(MatrixError) as too_big:
            await handle.send_file("x" * 2000, "big.txt")
        assert too_big.value.status_code == 413
