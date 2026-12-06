"""Agents end to end, with Pydantic AI's FunctionModel standing in for an LLM."""

from __future__ import annotations

import os
import struct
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


async def test_agents_write_documents_and_work_from_the_latest_version(database_url: str) -> None:
    seen: list[tuple[str, list[ModelMessage]]] = []
    returns: list[str] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        done = [p for p in messages[-1].parts if isinstance(p, ToolReturnPart)]
        if done:
            returns.append(str(done[0].content))
            return ModelResponse(parts=[TextPart("Done.")])
        prompt = last_prompt(messages)
        seen.append((info.instructions or "", messages))
        if "draft" in prompt:
            args = {"title": "Release notes", "content": "# Notes\n- faster sync\n"}
            return ModelResponse(parts=[ToolCallPart("create_document", args)])
        doc_id = prompt.rsplit(" ", 1)[-1]
        if "read" in prompt:
            return ModelResponse(parts=[ToolCallPart("read_document", {"document_id": doc_id})])
        new = {"document_id": doc_id, "content": "# Notes\n- faster sync\n- dark theme\n"}
        return ModelResponse(parts=[ToolCallPart("update_document", new)])

    helper = MatrixAgent(localpart="helper", model=FunctionModel(respond), artifacts=True)
    assert {t["name"] for t in helper.tools_summary()} == {
        "create_document",
        "update_document",
        "read_document",
    }

    async with TestHomeserver(database_url=database_url, agents=[helper]) as hs:
        alice = await hs.login("alice")
        bob = await hs.login("bob")
        room = await alice.create_room(name="Team", invite=[bob.user_id, BOT])
        await bob.post(f"/v3/rooms/{room}/join")
        await hs.agents_idle()

        # The agent creates a document: a file message with fcs.artifact, in the thread.
        asked = await alice.send(room, "helper, draft the release notes")
        await hs.agents_idle()
        created, answer = agent_messages(await alice.messages(room))
        content = created["content"]
        meta = content["fcs.artifact"]
        doc_id = meta["id"]
        assert meta == {"id": doc_id, "kind": "markdown", "title": "Release notes", "version": 1}
        assert content["msgtype"] == "m.file"
        assert (content["body"], content["filename"]) == ("Release notes", "release-notes.md")
        assert content["info"] == {"mimetype": "text/markdown; charset=utf-8", "size": 22}
        assert content["m.relates_to"]["event_id"] == asked
        assert content["fcs.agent"]["status"] == "file"
        assert answer["content"]["body"] == "Done."
        # The room had no documents yet: only the advice on writing them.
        assert "create_document" in seen[0][0]
        assert "Documents in this room" not in seen[0][0]

        # Bob saves version 2 (as the web client's editor will), in the main timeline.
        text = "# Notes\n- faster sync\n- new theme\n"
        resp = await bob.http.post(
            "/chat/_matrix/media/v3/upload?filename=release-notes.md",
            content=text.encode(),
            headers={"Authorization": f"Bearer {bob.token}", "Content-Type": "text/markdown"},
        )
        url = resp.json()["content_uri"]
        await bob.send(
            room,
            {
                "msgtype": "m.file",
                "body": "Release notes for helper (version 2)",  # names the agent
                "filename": "release-notes.md",
                "url": url,
                "info": {"mimetype": "text/markdown", "size": len(text)},
                "fcs.artifact": {**meta, "version": 2},
            },
        )
        await hs.agents_idle()
        assert len(seen) == 1  # saving a version doesn't ask the agent anything
        room_handle = RoomHandle(hs.server, room, BOT)
        (latest,) = await room_handle.artifacts()
        assert (latest.version, latest.sender) == (2, bob.user_id)
        assert await room_handle.read_artifact(doc_id) == text

        # In the thread, the agent sees the shared document in its history and
        # Bob's version (the latest) in its instructions; it sends version 3.
        await alice.send(
            room,
            {
                "msgtype": "m.text",
                "body": f"helper, add dark theme to {doc_id}",
                "m.relates_to": {"rel_type": "m.thread", "event_id": asked},
            },
        )
        await hs.agents_idle()
        instructions, history = seen[1]
        assert f'<document id="{doc_id}">' in instructions
        assert "version 2), last changed by Bob Brown" in instructions
        assert "- new theme" in instructions
        shared = [
            p.content
            for m in history
            if isinstance(m, ModelResponse)
            for p in m.parts
            if isinstance(p, TextPart)
        ]
        assert f'[shared document "Release notes" (markdown, id {doc_id}, version 1)]' in shared

        updated_event = agent_messages(await alice.messages(room))[-2]
        updated, updated_id = updated_event["content"], updated_event["event_id"]
        assert updated["fcs.artifact"] == {**meta, "version": 3}
        assert updated["body"] == "Release notes (version 3)"
        assert updated["m.relates_to"]["event_id"] == asked
        assert await room_handle.read_artifact(doc_id) == "# Notes\n- faster sync\n- dark theme\n"

        assert returns[-1] == f'Shared document "Release notes" (markdown, id {doc_id}, version 3).'

        # Errors go back to the model as the tool's result, not to the room.
        for ask, expected in [
            ("update nope", "Not updated: no document with id nope in this room."),
            ("read nope", "There is no document with id nope in this room."),
            (f"read {doc_id}", "- dark theme"),
        ]:
            await alice.send(room, f"helper, {ask}")
            await hs.agents_idle()
            assert expected in returns[-1]

        # A redacted version doesn't count: the latest is version 2 again.
        await alice.put(f"/v3/rooms/{room}/redact/{updated_id}/r1", {})
        restored = await room_handle.artifact(doc_id)
        assert restored is not None and restored.version == 2


async def test_agents_leave_documents_alone_while_someone_edits(database_url: str) -> None:
    instructions: list[str] = []
    returns: list[str] = []

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        done = [p for p in messages[-1].parts if isinstance(p, ToolReturnPart)]
        if done:
            returns.append(str(done[0].content))
            return ModelResponse(parts=[TextPart("Done.")])
        instructions.append(info.instructions or "")
        doc_id = last_prompt(messages).rsplit(" ", 1)[-1]
        args = {"document_id": doc_id, "content": "agent's text\n"}
        return ModelResponse(parts=[ToolCallPart("update_document", args)])

    helper = MatrixAgent(localpart="helper", model=FunctionModel(respond), artifacts=True)
    async with TestHomeserver(database_url=database_url, agents=[helper]) as hs:
        alice = await hs.login("alice")
        bob = await hs.login("bob")
        room = await alice.create_room(name="Team", invite=[bob.user_id, BOT])
        await bob.post(f"/v3/rooms/{room}/join")
        await hs.agents_idle()
        handle = RoomHandle(hs.server, room, BOT)
        doc = await handle.send_artifact("first\n", title="Plan")

        now = int(time.time() * 1000)
        editing = {"id": doc.id, "editing": True, "started_ts": now, "expires_ts": now + 600_000}
        await bob.send(room, editing, "fcs.artifact.editing")
        await alice.send(room, {**editing, "started_ts": now + 5}, "fcs.artifact.editing")
        # Another document, and an expired session, don't count.
        await alice.send(room, {**editing, "id": "other"}, "fcs.artifact.editing")
        await hs.agents_idle()
        editors = await handle.artifact_editors(doc.id)
        assert [e.user_id for e in editors] == [bob.user_id, alice.user_id]  # first to start first

        await alice.send(room, f"helper, update {doc.id}")
        await hs.agents_idle()
        assert returns[-1].startswith(f"Not updated: {bob.user_id} and {alice.user_id} are editing")
        assert (
            "(being edited by Bob Brown and Alice Anders right now: don't update it)"
            in (instructions[-1])
        )
        assert await handle.read_artifact(doc.id) == "first\n"

        # They stop (or save): the agent may update it again.
        for client in (alice, bob):
            await client.send(room, {**editing, "editing": False}, "fcs.artifact.editing")
        await bob.send(room, {**editing, "expires_ts": now - 1}, "fcs.artifact.editing")  # expired
        assert await handle.artifact_editors(doc.id) == []
        await alice.send(room, f"helper, update {doc.id}")
        await hs.agents_idle()
        assert returns[-1] == f'Shared document "Plan" (markdown, id {doc.id}, version 2).'
        assert await handle.read_artifact(doc.id) == "agent's text\n"
