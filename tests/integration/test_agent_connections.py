"""Connections to company services (``agents.connections``): people connect their
own accounts, and agent tools act with the asker's token. Against fake services."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

pytest.importorskip("pydantic_ai")

from fastapi import FastAPI, Request, Response
from pydantic import ValidationError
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
from sqlalchemy import select

from fast_chat_server.agents import AgentContext, ConnectionNeeded, MatrixAgent
from fast_chat_server.settings import Settings
from fast_chat_server.storage.models import AgentRun, UserConnection
from fast_chat_server.testing.harness import MatrixTestClient, MatrixTestError, TestHomeserver
from tests.conftest import reset_postgres

SERVER = "eng.corp.example"
TRACKER = f"@tracker:{SERVER}"
KEY = base64.b64encode(b"k" * 32).decode()
ADMIN = "/chat/_fcs/admin/v1"
ACCOUNT = "/chat/_fcs/v1/account/connections"
JIRA = "https://jira.corp.example"
GITLAB = "https://gitlab.corp.example"
LEGACY = "https://legacy.corp.example"
SERVICES = [
    {"id": "jira", "kind": "jira", "base_url": JIRA + "/"},
    {"id": "gitlab", "kind": "gitlab", "base_url": GITLAB},
    {
        "id": "legacy",
        "name": "Legacy tracker",
        "base_url": LEGACY,
        "auth": "basic",
        "check_path": "/api/me",
    },
    {
        "id": "artifacts",
        "name": "Artifactory",
        "base_url": "https://artifacts.corp.example",
        "auth": "header",
        "header": "X-Api-Key",
    },
]


@pytest.fixture(autouse=True)
async def fresh_database(database_url: str) -> None:
    if database_url.startswith("postgresql"):
        await reset_postgres(database_url)


class FakeService:
    """Answers like Jira, GitLab or a basic-auth service: checks the token it's sent
    against the ones it knows, and records every request."""

    def __init__(self, tokens: dict[str, dict[str, Any]]) -> None:
        self.tokens = tokens  # credential -> the account it belongs to
        self.requests: list[dict[str, Any]] = []
        self.comments: list[tuple[str, str, str]] = []
        self.app = FastAPI()
        app = self.app

        def account(request: Request) -> dict[str, Any] | None:
            auth = request.headers.get("authorization", "")
            credential = auth.removeprefix("Bearer ").removeprefix("Basic ")
            if auth.startswith("Basic "):
                credential = base64.b64decode(credential).decode()
            credential = request.headers.get("x-api-key", credential)
            self.requests.append(
                {"path": request.url.path, "host": request.url.hostname, "auth": auth}
            )
            return self.tokens.get(credential)

        @app.get("/rest/api/2/myself")
        async def myself(request: Request) -> Any:
            who = account(request)
            if who is None:
                return Response(status_code=401)
            return {"name": who["login"], "displayName": who["name"], "active": True}

        @app.get("/api/v4/user")
        async def gitlab_user(request: Request) -> Any:
            who = account(request)
            if who is None:
                return Response(status_code=401)
            return {"username": who["login"], "name": who["name"]}

        @app.get("/api/me")
        async def legacy_me(request: Request) -> Any:
            who = account(request)
            return Response(status_code=401) if who is None else {"email": who["login"]}

        @app.get("/rest/api/2/search")
        async def search(request: Request) -> Any:
            who = account(request)
            if who is None:
                return Response(status_code=401)
            return {"issues": [{"key": "OPS-1", "fields": {"summary": f"{who['login']}'s bug"}}]}

        @app.post("/rest/api/2/issue/{key}/comment")
        async def comment(key: str, request: Request) -> Any:
            who = account(request)
            if who is None:
                return Response(status_code=401)
            self.comments.append((who["login"], key, (await request.json())["body"]))
            return Response(status_code=201)

        @app.get("/forbidden")
        async def forbidden(request: Request) -> Any:
            account(request)
            return Response(status_code=403)


def accounts() -> dict[str, dict[str, Any]]:
    return {
        "alice-jira-token-1234": {"login": "alice", "name": "Alice Anders"},
        "bob-jira-token-5678": {"login": "bob", "name": "Bob Brown"},
        "alice-gitlab-token": {"login": "alice", "name": "Alice Anders"},
        "alice.a:legacy-secret": {"login": "alice@corp.example", "name": "Alice"},
        "art-key-0000": {"login": "alice", "name": "Alice"},
    }


def last_request(messages: list[ModelMessage]) -> ModelRequest:
    request = messages[-1]
    assert isinstance(request, ModelRequest)
    return request


def tracker_model() -> FunctionModel:
    """Calls a tool chosen by the prompt, then answers with what the tool returned."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        parts = last_request(messages).parts
        returned = [p for p in parts if isinstance(p, ToolReturnPart)]
        if returned:
            return ModelResponse(parts=[TextPart(f"result: {returned[0].content}")])
        prompt = " ".join(str(p.content) for p in parts if isinstance(p, UserPromptPart)).lower()
        for word, tool, args in [
            ("comment", "add_comment", {"key": "OPS-1", "text": "on it"}),
            ("issues", "my_issues", {}),
            ("legacy", "legacy_me", {}),
            ("forbidden", "try_forbidden", {}),
        ]:
            if word in prompt:
                return ModelResponse(parts=[ToolCallPart(tool, args, tool_call_id="call-1")])
        return ModelResponse(parts=[TextPart("hello")])

    return FunctionModel(respond)


def make_tracker(**kwargs: Any) -> MatrixAgent[None]:
    agent = MatrixAgent(
        localpart="tracker",
        display_name="Tracker",
        model=tracker_model(),
        connections=kwargs.pop("connections", ["jira"]),
        **kwargs,
    )

    @agent.tool
    async def my_issues(ctx: RunContext[AgentContext[None]]) -> str:
        """My open issues."""
        jira = await ctx.deps.connection("jira")
        resp = await jira.get("/rest/api/2/search", params={"jql": "assignee = currentUser()"})
        resp.raise_for_status()
        return ", ".join(f"{i['key']} {i['fields']['summary']}" for i in resp.json()["issues"])

    @agent.tool(requires_approval=True)
    async def add_comment(ctx: RunContext[AgentContext[None]], key: str, text: str) -> str:
        """Comment on an issue."""
        jira = await ctx.deps.connection("jira")
        resp = await jira.post(f"/rest/api/2/issue/{key}/comment", json={"body": text})
        return f"commented ({resp.status_code})"

    @agent.tool
    async def legacy_me(ctx: RunContext[AgentContext[None]]) -> str:
        """Who am I on the legacy tracker (a connection the agent doesn't declare)."""
        legacy = await ctx.deps.connection("legacy")
        return str((await legacy.get("/api/me")).json())

    @agent.tool
    async def try_forbidden(ctx: RunContext[AgentContext[None]]) -> str:
        """A 403 is the tool's to handle, not a reason to reconnect."""
        jira = await ctx.deps.connection("jira")
        return f"status {(await jira.get('/forbidden')).status_code}"

    return agent


def homeserver(
    database_url: str, agents: list[Any], fake: FakeService | None = None, **agent_settings: Any
) -> TestHomeserver:
    settings = {"credentials_key": KEY, "connections": SERVICES, **agent_settings}
    hs = TestHomeserver(database_url=database_url, agents=agents, agent_settings=settings)
    if fake is not None:
        hs.server.connections.route_to_app(fake.app)
    return hs


def agent_messages(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [e for e in events if e["sender"] == TRACKER and e["type"] == "m.room.message"]


async def runs(hs: TestHomeserver) -> list[AgentRun]:
    async with hs.server.db.read() as session:
        return list((await session.execute(select(AgentRun))).scalars())


async def react(client: MatrixTestClient, room: str, event_id: str, key: str) -> None:
    await client.send(
        room,
        {"m.relates_to": {"rel_type": "m.annotation", "event_id": event_id, "key": key}},
        "m.reaction",
    )


async def test_connecting_an_account(database_url: str) -> None:
    fake = FakeService(accounts())
    async with homeserver(database_url, [make_tracker()], fake) as hs:
        alice = await hs.login("alice")
        account = await alice.get(ACCOUNT)
        assert account["available"] is True
        jira, gitlab, legacy, artifacts = account["services"]
        assert jira == {
            "id": "jira",
            "name": "Jira",
            "kind": "jira",
            "base_url": JIRA,
            "needs_username": False,
            "checks_token": True,
            "token_url": None,
            "connection": None,
        }
        assert (gitlab["name"], legacy["needs_username"], artifacts["checks_token"]) == (
            "GitLab",
            True,
            False,
        )

        # A token the service refuses isn't saved.
        with pytest.raises(MatrixTestError) as refused:
            await alice.put(f"{ACCOUNT}/jira", {"token": "wrong-token"})
        assert refused.value.status == 400
        assert "Jira refused the token (401)" in refused.value.body["error"]
        assert (await alice.get(ACCOUNT))["services"][0]["connection"] is None

        secret = "alice-jira-token-1234"
        saved = (await alice.put(f"{ACCOUNT}/jira", {"token": f"  {secret} "}))["connection"]
        assert saved["account_name"] == "Alice Anders (alice)"
        assert saved["token_hint"] == "1234"
        assert (saved["status"], saved["usable"]) == ("ok", True)
        assert fake.requests[-1] == {
            "path": "/rest/api/2/myself",
            "host": "jira.corp.example",
            "auth": f"Bearer {secret}",
        }
        assert secret not in json.dumps(await alice.get(ACCOUNT))
        async with hs.server.db.read() as session:
            row = await session.get(UserConnection, (alice.user_id, "jira"))
            assert row is not None and secret.encode() not in row.token_encrypted

        # Without a token: the saved one is checked again.
        again = (await alice.put(f"{ACCOUNT}/jira", {}))["connection"]
        assert again["account_name"] == "Alice Anders (alice)"
        assert fake.requests[-1]["auth"] == f"Bearer {secret}"

        gitlab_saved = await alice.put(f"{ACCOUNT}/gitlab", {"token": "alice-gitlab-token"})
        assert gitlab_saved["connection"]["account_name"] == "Alice Anders (alice)"
        assert gitlab_saved["connection"]["token_hint"] == "oken"

        # Basic auth needs the user name too.
        with pytest.raises(MatrixTestError):
            await alice.put(f"{ACCOUNT}/legacy", {"token": "legacy-secret"})
        legacy_saved = await alice.put(
            f"{ACCOUNT}/legacy", {"token": "legacy-secret", "username": "alice.a"}
        )
        assert legacy_saved["connection"]["username"] == "alice.a"
        assert legacy_saved["connection"]["account_name"] == "alice@corp.example"

        # A service without a check_path takes the token as it is.
        unchecked = await alice.put(f"{ACCOUNT}/artifacts", {"token": "short"})
        assert unchecked["connection"]["account_name"] is None
        assert unchecked["connection"]["token_hint"] is None  # too short to show any

        for bad in ({"token": ""}, {"token": "two words"}, {"token": 5}):
            with pytest.raises(MatrixTestError) as invalid:
                await alice.put(f"{ACCOUNT}/jira", bad)
            assert invalid.value.status == 400
        with pytest.raises(MatrixTestError) as unknown:
            await alice.put(f"{ACCOUNT}/nope", {"token": "x"})
        assert unknown.value.status == 404

        assert await alice.request("DELETE", f"{ACCOUNT}/jira") == {"removed": True}
        assert await alice.request("DELETE", f"{ACCOUNT}/jira") == {"removed": False}
        assert (await alice.get(ACCOUNT))["services"][0]["connection"] is None


async def test_tools_act_as_the_person_who_asked(database_url: str) -> None:
    fake = FakeService(accounts())
    async with homeserver(database_url, [make_tracker()], fake) as hs:
        alice = await hs.login("alice")
        bob = await hs.login("bob")
        room = await alice.create_room(invite=[TRACKER, bob.user_id])
        await bob.post(f"/v3/rooms/{room}/join")
        await hs.agents_idle()

        [entry] = (await alice.get("/chat/_fcs/v1/agents"))["agents"]
        assert entry["connections"] == [{"id": "jira", "name": "Jira", "connected": False}]
        assert entry["approval_by"] == "requester"

        # Not connected: a notice, no run, nothing sent to Jira. At most hourly.
        asked = await alice.send(room, "tracker show my issues")
        await hs.agents_idle()
        await alice.send(room, "tracker my issues please")
        await hs.agents_idle()
        [notice] = agent_messages(await alice.messages(room))
        content = notice["content"]
        assert content["msgtype"] == "m.notice"
        assert content["fcs.agent"]["status"] == "needs_connection"
        assert content["fcs.agent"]["user"] == alice.user_id
        assert content["fcs.agent"]["services"] == ["jira"]
        assert content["fcs.agent"]["reason"] == "missing"
        assert content["m.mentions"] == {"user_ids": [alice.user_id]}
        assert content["m.relates_to"] == {"m.in_reply_to": {"event_id": asked}}
        assert "Connections" in content["body"]
        assert await runs(hs) == []
        assert fake.requests == []

        await alice.put(f"{ACCOUNT}/jira", {"token": "alice-jira-token-1234"})
        await bob.put(f"{ACCOUNT}/jira", {"token": "bob-jira-token-5678"})
        connected = (await alice.get("/chat/_fcs/v1/agents"))["agents"][0]["connections"]
        assert connected == [{"id": "jira", "name": "Jira", "connected": True}]

        # Each person's question goes to Jira with their own token.
        await alice.send(room, "tracker show my issues")
        await hs.agents_idle()
        await bob.send(room, "tracker and my issues?")
        await hs.agents_idle()
        replies = [m["content"]["body"] for m in agent_messages(await alice.messages(room))]
        assert replies[-2:] == ["result: OPS-1 alice's bug", "result: OPS-1 bob's bug"]
        searches = [r for r in fake.requests if r["path"] == "/rest/api/2/search"]
        assert [s["auth"] for s in searches] == [
            "Bearer alice-jira-token-1234",
            "Bearer bob-jira-token-5678",
        ]

        # A 403 is the tool's business: the connection stays.
        await alice.send(room, "tracker try the forbidden one")
        await hs.agents_idle()
        assert agent_messages(await alice.messages(room))[-1]["content"]["body"] == (
            "result: status 403"
        )
        assert (await alice.get(ACCOUNT))["services"][0]["connection"]["status"] == "ok"


async def test_a_refused_token_asks_to_reconnect(database_url: str) -> None:
    fake = FakeService(accounts())
    async with homeserver(database_url, [make_tracker()], fake) as hs:
        alice = await hs.login("alice")
        dm = await alice.create_room(invite=[TRACKER], is_direct=True)
        await hs.agents_idle()
        await alice.put(f"{ACCOUNT}/jira", {"token": "alice-jira-token-1234"})

        del fake.tokens["alice-jira-token-1234"]  # revoked in Jira
        await alice.send(dm, "show my issues")
        await hs.agents_idle()
        notice = agent_messages(await alice.messages(dm))[-1]["content"]
        assert notice["fcs.agent"]["status"] == "needs_connection"
        assert notice["fcs.agent"]["reason"] == "refused"
        assert "refused your token" in notice["body"]
        [run] = await runs(hs)
        assert (run.status, run.error) == ("error", "needs connection jira (refused)")
        connection = (await alice.get(ACCOUNT))["services"][0]["connection"]
        assert (connection["status"], connection["usable"]) == ("refused", False)

        # Until they reconnect, the agent asks first instead of trying.
        await alice.send(dm, "show my issues")
        await hs.agents_idle()
        assert len(await runs(hs)) == 1

        fake.tokens["alice-jira-token-9999"] = {"login": "alice", "name": "Alice Anders"}
        await alice.put(f"{ACCOUNT}/jira", {"token": "alice-jira-token-9999"})
        await alice.send(dm, "show my issues")
        await hs.agents_idle()
        assert agent_messages(await alice.messages(dm))[-1]["content"]["body"] == (
            "result: OPS-1 alice's bug"
        )


async def test_connections_the_agent_did_not_declare(database_url: str) -> None:
    """A tool may ask for any configured connection: missing ones stop the run with
    the same notice."""
    fake = FakeService(accounts())
    async with homeserver(database_url, [make_tracker(connections=[])], fake) as hs:
        alice = await hs.login("alice")
        dm = await alice.create_room(invite=[TRACKER], is_direct=True)
        await hs.agents_idle()
        await alice.send(dm, "who am I on legacy")
        await hs.agents_idle()
        notice = agent_messages(await alice.messages(dm))[-1]["content"]
        assert notice["fcs.agent"]["services"] == ["legacy"]
        assert "Legacy tracker" in notice["body"]

        await alice.put(f"{ACCOUNT}/legacy", {"token": "legacy-secret", "username": "alice.a"})
        await alice.send(dm, "who am I on legacy")
        await hs.agents_idle()
        assert agent_messages(await alice.messages(dm))[-1]["content"]["body"] == (
            "result: {'email': 'alice@corp.example'}"
        )
        expected = "Basic " + base64.b64encode(b"alice.a:legacy-secret").decode()
        assert fake.requests[-1]["auth"] == expected


async def test_only_the_requester_approves_tools_acting_as_them(database_url: str) -> None:
    fake = FakeService(accounts())
    async with homeserver(database_url, [make_tracker()], fake) as hs:
        alice = await hs.login("alice")  # room creator: power level 100
        bob = await hs.login("bob")
        room = await alice.create_room(invite=[TRACKER, bob.user_id])
        await bob.post(f"/v3/rooms/{room}/join")
        await hs.agents_idle()
        await bob.put(f"{ACCOUNT}/jira", {"token": "bob-jira-token-5678"})

        await bob.send(room, "tracker comment on OPS-1")
        await hs.agents_idle()
        request = agent_messages(await alice.messages(room))[-1]
        info = request["content"]["fcs.agent.approval_request"]
        assert (info["approval_by"], info["requester"]) == ("requester", bob.user_id)
        assert "only Bob Brown can approve" in request["content"]["body"]

        # Alice has the power level, but the comment would be posted as Bob.
        await react(alice, room, request["event_id"], "✅")
        await hs.agents_idle()
        assert fake.comments == []
        await react(bob, room, request["event_id"], "✅")
        await hs.agents_idle()
        assert fake.comments == [("bob", "OPS-1", "on it")]
        assert agent_messages(await alice.messages(room))[-1]["content"]["body"] == (
            "result: commented (201)"
        )

        # Others with the power level may still deny.
        await bob.send(room, "tracker comment on OPS-1")
        await hs.agents_idle()
        request = agent_messages(await alice.messages(room))[-1]
        await react(alice, room, request["event_id"], "❌")
        await hs.agents_idle()
        assert len(fake.comments) == 1
        async with hs.server.db.read() as session:
            statuses = [r.status for r in (await session.execute(select(AgentRun))).scalars()]
        assert statuses.count("done") == 2

        # If bob's token is removed before he approves, he's asked to connect again.
        await bob.send(room, "tracker comment on OPS-1")
        await hs.agents_idle()
        request = agent_messages(await alice.messages(room))[-1]
        await bob.request("DELETE", f"{ACCOUNT}/jira")
        await react(bob, room, request["event_id"], "✅")
        await hs.agents_idle()
        notice = agent_messages(await alice.messages(room))[-1]["content"]
        assert notice["fcs.agent"]["status"] == "needs_connection"
        assert notice["fcs.agent"]["user"] == bob.user_id
        assert len(fake.comments) == 1


async def test_admins_and_deactivation(database_url: str) -> None:
    fake = FakeService(accounts())
    async with homeserver(database_url, [make_tracker()], fake) as hs:
        admin = await hs.login("admin")
        alice = await hs.login("alice")
        bob = await hs.login("bob")
        await alice.put(f"{ACCOUNT}/jira", {"token": "alice-jira-token-1234"})
        await alice.put(f"{ACCOUNT}/gitlab", {"token": "alice-gitlab-token"})
        await bob.put(f"{ACCOUNT}/jira", {"token": "bob-jira-token-5678"})

        info = await admin.get(f"{ADMIN}/server")
        assert info["agents"]["connections"] == [
            {"id": "jira", "name": "Jira", "users": 2},
            {"id": "gitlab", "name": "GitLab", "users": 1},
            {"id": "legacy", "name": "Legacy tracker", "users": 0},
            {"id": "artifacts", "name": "Artifactory", "users": 0},
        ]
        user = await admin.get(f"{ADMIN}/users/{alice.user_id}")
        assert [c["service"] for c in user["connections"]] == ["gitlab", "jira"]
        jira = user["connections"][1]
        assert (jira["name"], jira["account_name"]) == ("Jira", "Alice Anders (alice)")
        assert "token_hint" not in jira
        assert "alice-jira-token" not in json.dumps(user)

        removed = await admin.request("DELETE", f"{ADMIN}/users/{alice.user_id}/connections/jira")
        assert removed == {"user_id": alice.user_id, "service": "jira", "removed": True}
        with pytest.raises(MatrixTestError) as again:
            await admin.request("DELETE", f"{ADMIN}/users/{alice.user_id}/connections/jira")
        assert again.value.status == 404
        audit = await admin.get(f"{ADMIN}/audit", params={"target": alice.user_id})
        assert audit["entries"][0]["action"] == "remove_connection"
        assert audit["entries"][0]["detail"] == {"service": "jira"}

        await admin.post(f"{ADMIN}/users/{bob.user_id}/deactivate")
        async with hs.server.db.read() as session:
            left = (await session.execute(select(UserConnection.user_id))).scalars().all()
        assert left == [alice.user_id]  # her GitLab one


async def test_configuration(database_url: str, tmp_path: Path) -> None:
    def settings(**agents: Any) -> Settings:
        return Settings(server_name=SERVER, agents={"credentials_key": KEY, **agents})

    with pytest.raises(ValidationError, match=r"needs agents\.credentials_key"):
        Settings(server_name=SERVER, agents={"connections": SERVICES})
    with pytest.raises(ValidationError, match="duplicate ids jira"):
        settings(connections=[SERVICES[0], SERVICES[0]])
    with pytest.raises(ValidationError, match="needs the header"):
        settings(connections=[{"id": "x", "base_url": "https://x", "auth": "header"}])
    with pytest.raises(ValidationError, match="not an http"):
        settings(connections=[{"id": "x", "base_url": "ftp://x"}])
    with pytest.raises(ValidationError, match="no CA bundle"):
        settings(connections=[{"id": "x", "base_url": "https://x", "ca_bundle": "/nope.pem"}])
    with pytest.raises(ValidationError):
        settings(connections=[{"id": "Has Spaces", "base_url": "https://x"}])

    # An agent needing a service that isn't configured fails at startup.
    hs = homeserver(database_url, [make_tracker(connections=["jira", "servicenow"])])
    with pytest.raises(RuntimeError, match="servicenow"):
        async with hs:
            pass

    # An internal CA's bundle is used for that service's requests.
    import certifi

    with_ca = settings(
        connections=[{"id": "x", "base_url": "https://x.corp", "ca_bundle": certifi.where()}]
    )
    hs = TestHomeserver(database_url=database_url, agent_settings=with_ca.agents.model_dump())
    client = hs.server.connections.client(with_ca.agents.connections[0])
    assert client is hs.server.connections.client(with_ca.agents.connections[0])  # shared
    await hs.server.connections.close()

    # Explicit approval_by wins over the default.
    agent = make_tracker(approval_by="power_level")
    assert agent.approval_by == "power_level"
    assert MatrixAgent(localpart="plain", model=tracker_model()).approval_by == "power_level"
    with pytest.raises(TypeError):
        MatrixAgent(localpart="oops", model=tracker_model(), connections="jira")  # type: ignore[arg-type]


async def test_service_connection_stays_under_its_base_url(database_url: str) -> None:
    fake = FakeService(accounts())
    async with homeserver(database_url, [make_tracker()], fake) as hs:
        alice = await hs.login("alice")
        await alice.put(f"{ACCOUNT}/jira", {"token": "alice-jira-token-1234"})
        jira = await hs.server.connections.connect(alice.user_id, "jira")
        assert "alice-jira-token" not in repr(jira)
        assert jira.url("rest/api/2/myself") == f"{JIRA}/rest/api/2/myself"
        assert jira.url(f"{JIRA}/rest/api/2/search?startAt=50").startswith(JIRA)
        for elsewhere in ("https://evil.example/x", f"{JIRA}.evil.example/x"):
            with pytest.raises(ValueError):
                await jira.get(elsewhere)
        assert (await jira.get("/rest/api/2/myself")).json()["name"] == "alice"

        with pytest.raises(ConnectionNeeded) as missing:
            await hs.server.connections.connect(alice.user_id, "gitlab")
        assert (missing.value.service_id, missing.value.reason) == ("gitlab", "missing")
        with pytest.raises(ConnectionNeeded) as remote:
            await hs.server.connections.connect("@carol:sales.corp.example", "jira")
        assert remote.value.reason == "remote"
        with pytest.raises(LookupError):
            await hs.server.connections.connect(alice.user_id, "servicenow")
