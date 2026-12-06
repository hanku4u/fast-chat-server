"""Agents on people's own LLM providers (``agents.credentials = "user"``), against a
fake OpenAI-compatible server."""

from __future__ import annotations

import base64
import json
import os
from typing import Any

import pytest

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

pytest.importorskip("pydantic_ai")
pytest.importorskip("openai")

from fastapi import FastAPI, Request
from pydantic_ai import RunContext
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel
from sqlalchemy import select

from fast_chat_server.agents import AgentContext, MatrixAgent
from fast_chat_server.services.llm_providers import PublicOnlyTransport
from fast_chat_server.settings import Settings
from fast_chat_server.storage.models import AgentRun, UserLlmProvider
from fast_chat_server.testing.harness import MatrixTestClient, MatrixTestError, TestHomeserver
from tests.conftest import reset_postgres

SERVER = "eng.corp.example"
BOT = f"@helper:{SERVER}"
OPS = f"@ops:{SERVER}"
LLM = "http://llm.internal/v1"
OTHER_LLM = "http://other-llm.internal/v1"
KEY = base64.b64encode(b"k" * 32).decode()
ADMIN = "/chat/_fcs/admin/v1"
ACCOUNT = "/chat/_fcs/v1/account/llm"


@pytest.fixture(autouse=True)
async def fresh_database(database_url: str) -> None:
    if database_url.startswith("postgresql"):
        await reset_postgres(database_url)


class FakeLLM:
    """An OpenAI-compatible server: lists models, answers chat completions, and
    asks for the ``restart_service`` tool when the prompt mentions "restart"."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.app = FastAPI()

        @self.app.get("/v1/models")
        async def models(request: Request) -> Any:
            self.requests.append(
                {"path": "models", "host": request.url.hostname, **self._auth(request)}
            )
            return {"object": "list", "data": [{"id": "llama3"}, {"id": "qwen"}]}

        @self.app.post("/v1/chat/completions")
        async def chat(request: Request) -> Any:
            body = await request.json()
            self.requests.append(
                {
                    "path": "chat",
                    "host": request.url.hostname,
                    "model": body["model"],
                    **self._auth(request),
                }
            )
            last = body["messages"][-1]
            message: dict[str, Any] = {"role": "assistant", "content": None}
            if last["role"] == "tool":
                message["content"] = f"done: {last['content']}"
            elif "restart" in json.dumps(last) and body.get("tools"):
                message["tool_calls"] = [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "restart_service", "arguments": '{"name": "api"}'},
                    }
                ]
            else:
                message["content"] = f"{body['model']} says hi"
            return {
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "created": 0,
                "model": body["model"],
                "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }

    @staticmethod
    def _auth(request: Request) -> dict[str, Any]:
        return {"auth": request.headers.get("authorization")}

    def chats(self) -> list[dict[str, Any]]:
        return [r for r in self.requests if r["path"] == "chat"]


def never_called() -> FunctionModel:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        raise AssertionError("the agent's own model must not run")

    return FunctionModel(respond)


def server_model() -> FunctionModel:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        return ModelResponse(parts=[TextPart("the server pays for this")])

    return FunctionModel(respond)


def homeserver(
    database_url: str, agents: list[Any], fake: FakeLLM | None = None, **agents_settings: Any
) -> TestHomeserver:
    settings = {
        "credentials": "user",
        "credentials_key": KEY,
        "allowed_base_urls": [LLM, OTHER_LLM],
        **agents_settings,
    }
    hs = TestHomeserver(database_url=database_url, agents=agents, agent_settings=settings)
    if fake is not None:
        hs.server.llm.route_to_app(fake.app)
    return hs


def agent_messages(events: list[dict[str, Any]], agent: str = BOT) -> list[dict[str, Any]]:
    return [e for e in events if e["sender"] == agent and e["type"] == "m.room.message"]


async def delete(client: MatrixTestClient, path: str, expect: int = 200) -> Any:
    return await client.request("DELETE", path, expect=expect)


async def runs(hs: TestHomeserver) -> list[AgentRun]:
    async with hs.server.db.read() as session:
        return list((await session.execute(select(AgentRun))).scalars())


async def test_agents_need_the_askers_own_provider(database_url: str) -> None:
    fake = FakeLLM()
    bot = MatrixAgent(localpart="helper", model=never_called())
    async with homeserver(database_url, [bot], fake) as hs:
        alice = await hs.login("alice")
        dm = await alice.create_room(invite=[BOT], is_direct=True)
        await hs.agents_idle()

        listing = await alice.get("/chat/_fcs/v1/agents")
        assert listing["provider_configured"] is False
        [entry] = listing["agents"]
        assert entry["credentials"] == "user"
        assert entry["model"] is None

        # No provider: a notice instead of an answer, at most once an hour.
        await alice.send(dm, "hi")
        await hs.agents_idle()
        await alice.send(dm, "hello?")
        await hs.agents_idle()
        [notice] = agent_messages(await alice.messages(dm))
        assert notice["content"]["msgtype"] == "m.notice"
        assert notice["content"]["fcs.agent"]["status"] == "needs_provider"
        assert notice["content"]["fcs.agent"]["user"] == alice.user_id
        assert notice["content"]["m.mentions"] == {"user_ids": [alice.user_id]}
        assert "AI provider" in notice["content"]["body"]
        assert await runs(hs) == []
        assert fake.chats() == []

        account = await alice.get(ACCOUNT)
        assert account["available"] is True
        assert account["provider"] is None
        assert account["options"] == {
            "providers": ["openai", "openai_compatible"],
            "base_urls": [LLM, OTHER_LLM],
            "custom_base_urls": False,
        }

        # Listing the models checks the key works.
        secret = "sk-alice-secret-1234"
        choice = {"provider": "openai_compatible", "base_url": LLM + "/", "api_key": secret}
        models = await alice.post(f"{ACCOUNT}/models", choice)
        assert models == {"models": ["llama3", "qwen"]}
        assert fake.requests[-1]["auth"] == f"Bearer {secret}"

        saved = await alice.put(ACCOUNT, {**choice, "model": "llama3"})
        assert saved["provider"]["base_url"] == LLM
        assert saved["provider"]["api_key_hint"] == "1234"
        assert saved["provider"]["usable"] is True
        assert secret not in json.dumps(saved)
        assert secret not in json.dumps(await alice.get(ACCOUNT))
        async with hs.server.db.read() as session:
            row = await session.get(UserLlmProvider, alice.user_id)
            assert row is not None and row.api_key_encrypted is not None
            assert secret.encode() not in row.api_key_encrypted
        assert (await alice.get("/chat/_fcs/v1/agents"))["provider_configured"] is True

        # Now the agent answers, on alice's provider, model and key.
        await alice.send(dm, "hi again")
        await hs.agents_idle()
        reply = agent_messages(await alice.messages(dm))[-1]
        assert reply["content"]["body"] == "llama3 says hi"
        assert reply["content"]["fcs.agent"]["model"] == "llama3"
        [chat] = fake.chats()
        assert chat["model"] == "llama3"
        assert chat["auth"] == f"Bearer {secret}"
        assert chat["host"] == "llm.internal"
        [run] = await runs(hs)
        assert (run.paid_by, run.model, run.requester) == ("user", "llama3", alice.user_id)
        assert (run.input_tokens, run.output_tokens) == (10, 5)
        usage = (await alice.get(ACCOUNT))["usage"]
        assert usage == {"days": 30, "runs": 1, "input_tokens": 10, "output_tokens": 5}

        # Removing it stops the agent again.
        assert await delete(alice, ACCOUNT) == {"removed": True}
        assert (await alice.get(ACCOUNT))["provider"] is None


async def test_each_person_pays_for_their_own_questions(database_url: str) -> None:
    fake = FakeLLM()
    bot = MatrixAgent(localpart="helper", model=never_called())
    async with homeserver(database_url, [bot], fake) as hs:
        alice = await hs.login("alice")
        bob = await hs.login("bob")
        room = await alice.create_room(invite=[BOT, bob.user_id])
        await bob.post(f"/v3/rooms/{room}/join")
        await hs.agents_idle()
        await alice.put(
            ACCOUNT,
            {"provider": "openai_compatible", "base_url": LLM, "model": "qwen", "api_key": "a-key"},
        )
        # Bob's server needs no key: he leaves it empty.
        await bob.put(
            ACCOUNT,
            {
                "provider": "openai_compatible",
                "base_url": OTHER_LLM,
                "model": "llama3",
                "api_key": "",
            },
        )
        assert (await bob.get(ACCOUNT))["provider"]["has_api_key"] is False

        # Carol has none: the notice is a reply in the room, not a new thread.
        carol = await hs.login("admin")
        await alice.post(f"/v3/rooms/{room}/invite", {"user_id": carol.user_id})
        await carol.post(f"/v3/rooms/{room}/join")
        asked = await carol.send(room, "helper can you hear me")
        await hs.agents_idle()
        [notice] = agent_messages(await alice.messages(room))
        assert notice["content"]["fcs.agent"]["status"] == "needs_provider"
        assert notice["content"]["m.relates_to"] == {"m.in_reply_to": {"event_id": asked}}

        await alice.send(room, "helper what's up")
        await hs.agents_idle()
        await bob.send(room, "helper and for me?")
        await hs.agents_idle()
        first, second = fake.chats()
        assert (first["host"], first["model"], first["auth"]) == (
            "llm.internal",
            "qwen",
            "Bearer a-key",
        )
        # Never the server's own OPENAI_API_KEY: a placeholder when there's no key.
        assert (second["host"], second["model"], second["auth"]) == (
            "other-llm.internal",
            "llama3",
            "Bearer none",
        )
        assert sorted((r.requester, r.paid_by) for r in await runs(hs)) == [
            (alice.user_id, "user"),
            (bob.user_id, "user"),
        ]


async def test_server_paid_agents(database_url: str) -> None:
    fake = FakeLLM()
    helper = MatrixAgent(localpart="helper", model=never_called())
    ops = MatrixAgent(localpart="ops", model=server_model(), credentials="server")
    async with homeserver(database_url, [helper, ops], fake) as hs:
        alice = await hs.login("alice")
        dm = await alice.create_room(invite=[OPS], is_direct=True)
        await hs.agents_idle()
        listing = {a["user_id"]: a for a in (await alice.get("/chat/_fcs/v1/agents"))["agents"]}
        assert listing[OPS]["credentials"] == "server"
        assert listing[BOT]["credentials"] == "user"

        await alice.send(dm, "hi")
        await hs.agents_idle()
        [reply] = agent_messages(await alice.messages(dm), OPS)
        assert reply["content"]["body"] == "the server pays for this"
        [run] = await runs(hs)
        assert run.paid_by == "server"
        assert fake.requests == []


async def test_user_agents_need_a_credentials_key(database_url: str) -> None:
    with pytest.raises(ValueError, match="credentials_key"):
        Settings(server_name=SERVER, agents={"credentials": "user"})

    # The server default is "server", but one agent asks for people's providers.
    bot = MatrixAgent(localpart="helper", model=never_called(), credentials="user")
    hs = TestHomeserver(database_url=database_url, agents=[bot])
    with pytest.raises(RuntimeError, match="credentials_key"):
        async with hs:
            pass

    hs = homeserver(database_url, [], credentials_key="too short")
    with pytest.raises(RuntimeError, match="32 bytes"):
        async with hs:
            pass


async def test_a_saved_key_stays_with_its_base_url(database_url: str) -> None:
    fake = FakeLLM()
    bot = MatrixAgent(localpart="helper", model=never_called())
    async with homeserver(database_url, [bot], fake) as hs:
        alice = await hs.login("alice")
        await alice.put(
            ACCOUNT,
            {
                "provider": "openai_compatible",
                "base_url": LLM,
                "model": "qwen",
                "api_key": "secret-key",
            },
        )
        # Leaving the key out keeps it, for the same base URL.
        await alice.post(f"{ACCOUNT}/models", {"provider": "openai_compatible", "base_url": LLM})
        assert fake.requests[-1]["auth"] == "Bearer secret-key"
        saved = await alice.put(
            ACCOUNT, {"provider": "openai_compatible", "base_url": LLM, "model": "llama3"}
        )
        assert saved["provider"]["has_api_key"] is True
        assert saved["provider"]["model"] == "llama3"

        # Not for another one: the saved key is never sent somewhere new.
        await alice.post(
            f"{ACCOUNT}/models", {"provider": "openai_compatible", "base_url": OTHER_LLM}
        )
        assert fake.requests[-1]["auth"] == "Bearer none"
        with pytest.raises(MatrixTestError) as err:
            await alice.put(ACCOUNT, {"provider": "openai", "model": "gpt-5"})
        assert err.value.status == 400 and "API key" in err.value.body["error"]

        # Only the base URLs an admin allowed.
        for base_url in ("http://169.254.169.254/v1", "https://api.example.com/v1", None):
            with pytest.raises(MatrixTestError) as err:
                await alice.put(
                    ACCOUNT,
                    {
                        "provider": "openai_compatible",
                        "base_url": base_url,
                        "model": "m",
                        "api_key": "k",
                    },
                )
            assert err.value.status == 400
        for bad in ({"provider": "anthropic", "model": "m"}, {"provider": "openai", "model": " "}):
            with pytest.raises(MatrixTestError) as err:
                await alice.put(ACCOUNT, {**bad, "api_key": "k"})
            assert err.value.status == 400

        # A provider error comes back as a 400 with its message.
        fake.app.router.routes = [r for r in fake.app.router.routes if r.path != "/v1/models"]  # type: ignore[attr-defined]
        with pytest.raises(MatrixTestError) as err:
            await alice.post(
                f"{ACCOUNT}/models", {"provider": "openai_compatible", "base_url": LLM}
            )
        assert err.value.status == 400 and "404" in err.value.body["error"]


async def test_public_base_urls(database_url: str) -> None:
    fake = FakeLLM()
    bot = MatrixAgent(localpart="helper", model=never_called())
    async with homeserver(
        database_url, [bot], fake, allow_public_base_urls=True, openai=False
    ) as hs:
        alice = await hs.login("alice")
        options = (await alice.get(ACCOUNT))["options"]
        assert options["providers"] == ["openai_compatible"]
        assert options["custom_base_urls"] is True

        for base_url in (
            "http://llm.example.com/v1",  # https only
            "https://10.1.2.3/v1",
            "https://[::1]/v1",
            "https://user:pw@llm.example.com/v1",
        ):
            with pytest.raises(MatrixTestError) as err:
                await alice.post(
                    f"{ACCOUNT}/models", {"provider": "openai_compatible", "base_url": base_url}
                )
            assert err.value.status == 400, base_url

        # Checked again on every request: the host must resolve to public addresses.
        addresses = ["10.0.0.5"]

        async def resolve(host: str, port: int) -> list[str]:
            return addresses

        transport = hs.server.llm.client(True)._transport
        assert isinstance(transport, PublicOnlyTransport)
        transport.resolve = resolve  # type: ignore[method-assign]
        choice = {"provider": "openai_compatible", "base_url": "https://llm.example.com/v1"}
        with pytest.raises(MatrixTestError) as err:
            await alice.post(f"{ACCOUNT}/models", choice)
        assert "isn't allowed" in err.value.body["error"]
        assert fake.requests == []
        addresses = ["93.184.216.34", "2606:2800:220:1::1"]
        assert (await alice.post(f"{ACCOUNT}/models", choice))["models"] == ["llama3", "qwen"]
        assert fake.requests[-1]["host"] == "llm.example.com"


def make_ops(restarted: list[str]) -> MatrixAgent[None]:
    agent = MatrixAgent(localpart="helper", model=never_called(), approval_power_level=50)

    @agent.tool(requires_approval=True)
    async def restart_service(ctx: RunContext[AgentContext[None]], name: str) -> str:
        """Restart a service."""
        restarted.append(name)
        return f"{name} restarted"

    return agent


async def test_approved_runs_stay_on_the_askers_provider(database_url: str) -> None:
    fake = FakeLLM()
    restarted: list[str] = []
    async with homeserver(database_url, [make_ops(restarted)], fake) as hs:
        alice = await hs.login("alice")  # room creator: power 100, no provider
        bob = await hs.login("bob")
        room = await alice.create_room(invite=[BOT, bob.user_id])
        await bob.post(f"/v3/rooms/{room}/join")
        await hs.agents_idle()
        await bob.put(
            ACCOUNT,
            {
                "provider": "openai_compatible",
                "base_url": LLM,
                "model": "qwen",
                "api_key": "bob-key",
            },
        )

        async def ask_and_approve() -> None:
            await bob.send(room, "helper restart the api")
            await hs.agents_idle()
            request = agent_messages(await alice.messages(room))[-1]
            assert request["content"]["fcs.agent"]["status"] == "awaiting_approval"
            assert request["content"]["fcs.agent"]["model"] == "qwen"
            await alice.send(
                room,
                {
                    "m.relates_to": {
                        "rel_type": "m.annotation",
                        "event_id": request["event_id"],
                        "key": "✅",
                    }
                },
                "m.reaction",
            )

        await ask_and_approve()
        await hs.agents_idle()
        assert restarted == ["api"]
        assert agent_messages(await alice.messages(room))[-1]["content"]["body"] == (
            "done: api restarted"
        )
        assert [c["auth"] for c in fake.chats()] == ["Bearer bob-key", "Bearer bob-key"]

        # If bob removes his provider before the approval, the run can't go on.
        await bob.send(room, "helper restart the api")
        await hs.agents_idle()
        request = agent_messages(await alice.messages(room))[-1]
        await delete(bob, ACCOUNT)
        await alice.send(
            room,
            {
                "m.relates_to": {
                    "rel_type": "m.annotation",
                    "event_id": request["event_id"],
                    "key": "✅",
                }
            },
            "m.reaction",
        )
        await hs.agents_idle()
        assert restarted == ["api"]
        notice = agent_messages(await alice.messages(room))[-1]
        assert notice["content"]["fcs.agent"]["status"] == "needs_provider"
        assert notice["content"]["fcs.agent"]["user"] == bob.user_id
        statuses = sorted((r.status, r.error) for r in await runs(hs))
        assert statuses == [("done", None), ("error", "no provider")]


async def test_admin_and_deactivation(database_url: str) -> None:
    fake = FakeLLM()
    bot = MatrixAgent(localpart="helper", model=never_called())
    async with homeserver(database_url, [bot], fake) as hs:
        admin = await hs.login("admin")
        alice = await hs.login("alice")
        bob = await hs.login("bob")
        choice = {"provider": "openai_compatible", "base_url": LLM, "model": "qwen"}
        await alice.put(ACCOUNT, {**choice, "api_key": "alice-key-5678"})
        await bob.put(ACCOUNT, {**choice, "api_key": "bob-key-9999"})

        info = await admin.get(f"{ADMIN}/server")
        assert info["agents"] == {
            "registered": 1,
            "credentials": "user",
            "own_providers_available": True,
            "users_with_provider": 2,
            "connections": [],
        }
        user = await admin.get(f"{ADMIN}/users/{alice.user_id}")
        assert user["llm_provider"]["model"] == "qwen"
        assert "api_key_hint" not in user["llm_provider"]
        assert "5678" not in json.dumps(user)

        with pytest.raises(MatrixTestError) as err:
            await delete(alice, f"{ADMIN}/users/{bob.user_id}/llm")
        assert err.value.status == 403
        assert await delete(admin, f"{ADMIN}/users/{alice.user_id}/llm") == {
            "user_id": alice.user_id,
            "removed": True,
        }
        assert (await alice.get(ACCOUNT))["provider"] is None
        with pytest.raises(MatrixTestError) as err:
            await delete(admin, f"{ADMIN}/users/{alice.user_id}/llm")
        assert err.value.status == 404
        audit = await admin.get(f"{ADMIN}/audit", params={"target": alice.user_id})
        assert audit["entries"][0]["action"] == "remove_llm_provider"

        # Deactivating someone removes their key too.
        await admin.post(f"{ADMIN}/users/{bob.user_id}/deactivate", {"leave_rooms": False})
        async with hs.server.db.read() as session:
            assert await session.get(UserLlmProvider, bob.user_id) is None


async def test_a_changed_credentials_key(database_url: str) -> None:
    bot = MatrixAgent(localpart="helper", model=never_called())
    async with homeserver(database_url, [bot], FakeLLM()) as hs:
        alice = await hs.login("alice")
        await alice.put(
            ACCOUNT,
            {
                "provider": "openai_compatible",
                "base_url": LLM,
                "model": "qwen",
                "api_key": "k-1234",
            },
        )

    # After the key changes, saved keys can't be read: people enter them again.
    other_key = base64.b64encode(b"z" * 32).decode()
    fake = FakeLLM()
    bot = MatrixAgent(localpart="helper", model=never_called())
    async with homeserver(database_url, [bot], fake, credentials_key=other_key) as hs:
        alice = await hs.login("alice")
        provider = (await alice.get(ACCOUNT))["provider"]
        assert provider["usable"] is False
        assert (await alice.get("/chat/_fcs/v1/agents"))["provider_configured"] is False
        with pytest.raises(MatrixTestError) as err:
            await alice.post(
                f"{ACCOUNT}/models", {"provider": "openai_compatible", "base_url": LLM}
            )
        assert "enter it again" in err.value.body["error"]
        assert fake.requests == []

    # Without a key, the account API says so.
    async with TestHomeserver(
        database_url=database_url, agents=[MatrixAgent(localpart="helper", model=server_model())]
    ) as hs:
        alice = await hs.login("alice")
        account = await alice.get(ACCOUNT)
        assert account["available"] is False and account["provider"] is None
        with pytest.raises(MatrixTestError) as err:
            await alice.put(ACCOUNT, {"provider": "openai", "model": "m", "api_key": "k"})
        assert err.value.status == 403
