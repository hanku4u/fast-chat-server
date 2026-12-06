"""The example GitLab, Jira and Confluence tools (``examples/company_tools``), run by
an agent against fake services: the requests they send, what they tell the model,
approvals by the requester, and errors."""

from __future__ import annotations

import base64
import importlib.util
import json
import os
from pathlib import Path
from typing import Any

import pytest

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")

pytest.importorskip("pydantic_ai")

from fastapi import FastAPI, Request, Response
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

from fast_chat_server.agents import MatrixAgent
from fast_chat_server.testing.harness import MatrixTestClient, TestHomeserver
from tests.conftest import reset_postgres

EXAMPLE = Path(__file__).parents[2] / "examples" / "company_tools" / "company_tools.py"
spec = importlib.util.spec_from_file_location("company_tools", EXAMPLE)
assert spec is not None and spec.loader is not None
company_tools: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(company_tools)

SERVER = "eng.corp.example"
ASSISTANT = f"@assistant:{SERVER}"
ACCOUNT = "/chat/_fcs/v1/account/connections"
KEY = base64.b64encode(b"k" * 32).decode()
GITLAB = "https://gitlab.corp.example"
JIRA = "https://jira.corp.example"
WIKI = "https://wiki.corp.example"
SERVICES = [
    {"id": "gitlab", "kind": "gitlab", "base_url": GITLAB},
    {"id": "jira", "kind": "jira", "base_url": JIRA},
    {"id": "confluence", "kind": "confluence", "base_url": WIKI},
]
TOKENS = {
    "gitlab": "alice-gitlab-token",
    "jira": "alice-jira-token",
    "confluence": "alice-wiki-token",
}


@pytest.fixture(autouse=True)
async def fresh_database(database_url: str) -> None:
    if database_url.startswith("postgresql"):
        await reset_postgres(database_url)


class FakeCorp:
    """GitLab, Jira and Confluence in one app (told apart by path), knowing Alice's
    tokens. Records every request and everything created."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.created: list[tuple[str, dict[str, Any]]] = []
        app = self.app = FastAPI()

        async def who(request: Request) -> bool:
            self.requests.append(
                {
                    "method": request.method,
                    "host": request.url.hostname,
                    "path": request.url.path,
                    "raw_path": request.scope["raw_path"].decode(),
                    "params": dict(request.query_params),
                    "auth": request.headers.get("authorization"),
                }
            )
            return (
                request.headers.get("authorization", "").removeprefix("Bearer ") in TOKENS.values()
            )

        def refused() -> Response:
            return Response(status_code=401)

        # GitLab
        @app.get("/api/v4/user")
        async def gitlab_user(request: Request) -> Any:
            return (
                {"username": "alice", "name": "Alice Anders"} if await who(request) else refused()
            )

        @app.get("/api/v4/merge_requests")
        async def merge_requests(request: Request) -> Any:
            if not await who(request):
                return refused()
            return [
                {
                    "references": {"full": "platform/api!12"},
                    "title": "Cache the session lookups",
                    "web_url": f"{GITLAB}/platform/api/-/merge_requests/12",
                }
            ]

        @app.get("/api/v4/projects/{project:path}/merge_requests/{iid}")
        async def merge_request(project: str, iid: int, request: Request) -> Any:
            if not await who(request):
                return refused()
            if project == "secret/repo":
                return Response(status_code=403)
            return {
                "title": "Cache the session lookups",
                "state": "opened",
                "author": {"name": "Bob Brown"},
                "source_branch": "cache-sessions",
                "target_branch": "main",
                "web_url": f"{GITLAB}/{project}/-/merge_requests/{iid}",
                "description": "Saves a query per request.",
            }

        @app.post("/api/v4/projects/{project:path}/merge_requests/{iid}/notes")
        async def note(project: str, iid: int, request: Request) -> Any:
            if not await who(request):
                return refused()
            self.created.append(
                ("mr-note", {"project": project, "iid": iid, **await request.json()})
            )
            return Response(status_code=201, content="{}")

        @app.post("/api/v4/projects/{project:path}/issues")
        async def gitlab_issue(project: str, request: Request) -> Any:
            if not await who(request):
                return refused()
            self.created.append(("gitlab-issue", {"project": project, **await request.json()}))
            return {"iid": 31, "web_url": f"{GITLAB}/{project}/-/issues/31"}

        # Jira
        @app.get("/rest/api/2/myself")
        async def myself(request: Request) -> Any:
            if not await who(request):
                return refused()
            return {"name": "alice", "displayName": "Alice Anders"}

        @app.get("/rest/api/2/search")
        async def search(request: Request) -> Any:
            if not await who(request):
                return refused()
            return {
                "total": 3,
                "issues": [
                    {
                        "key": "OPS-7",
                        "fields": {
                            "summary": "Roll out the new build",
                            "status": {"name": "In Progress"},
                            "assignee": {"displayName": "Alice Anders"},
                        },
                    },
                    {
                        "key": "OPS-9",
                        "fields": {"summary": "Rotate certificates", "assignee": None},
                    },
                ],
            }

        @app.get("/rest/api/2/issue/{key}")
        async def issue(key: str, request: Request) -> Any:
            if not await who(request):
                return refused()
            if key == "OPS-404":
                return Response(status_code=404)
            return {
                "fields": {
                    "summary": "Roll out the new build",
                    "status": {"name": "In Progress"},
                    "assignee": {"displayName": "Alice Anders"},
                    "description": "Deploy 2.4 to production.",
                    "comment": {
                        "comments": [
                            {"author": {"displayName": "Bob Brown"}, "body": "Staging is green."}
                        ]
                    },
                }
            }

        @app.post("/rest/api/2/issue/{key}/comment")
        async def comment(key: str, request: Request) -> Any:
            if not await who(request):
                return refused()
            self.created.append(("jira-comment", {"key": key, **await request.json()}))
            return Response(status_code=201, content="{}")

        @app.post("/rest/api/2/issue")
        async def create_issue(request: Request) -> Any:
            if not await who(request):
                return refused()
            self.created.append(("jira-issue", await request.json()))
            return Response(status_code=201, content=json.dumps({"key": "OPS-10"}))

        # Confluence
        @app.get("/rest/api/user/current")
        async def current(request: Request) -> Any:
            if not await who(request):
                return refused()
            return {"username": "alice", "displayName": "Alice Anders"}

        @app.get("/rest/api/content/search")
        async def content_search(request: Request) -> Any:
            if not await who(request):
                return refused()
            return {
                "results": [
                    {
                        "id": "123",
                        "title": "Release runbook",
                        "_links": {"webui": "/display/ENG/Release+runbook"},
                    }
                ]
            }

        @app.get("/rest/api/content/{page_id}")
        async def page(page_id: str, request: Request) -> Any:
            if not await who(request):
                return refused()
            return {
                "id": page_id,
                "title": "Release runbook",
                "space": {"key": "ENG"},
                "version": {"number": 4},
                "_links": {"webui": "/display/ENG/Release+runbook"},
                "body": {
                    "storage": {
                        "value": "<h2>Steps</h2><ol><li>Tag the release</li>"
                        "<li>Deploy &amp; watch</li></ol><p>Ask <b>#ops</b> if stuck.</p>"
                    }
                },
            }

        @app.post("/rest/api/content")
        async def create_page(request: Request) -> Any:
            if not await who(request):
                return refused()
            self.created.append(("page", await request.json()))
            return {"id": "456", "_links": {"webui": "/display/ENG/Notes"}}


def scripted_model() -> FunctionModel:
    """Calls the tool the message names ("call <tool> <json args>"), then answers
    with what it returned."""

    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        request = messages[-1]
        assert isinstance(request, ModelRequest)
        returned = [p for p in request.parts if isinstance(p, ToolReturnPart)]
        if returned:
            return ModelResponse(parts=[TextPart(f"result: {returned[0].content}")])
        prompt = " ".join(str(p.content) for p in request.parts if isinstance(p, UserPromptPart))
        name, _, args = prompt[prompt.rindex("call ") + 5 :].strip().partition(" ")
        return ModelResponse(
            parts=[ToolCallPart(name, json.loads(args or "{}"), tool_call_id="call-1")]
        )

    return FunctionModel(respond)


def make_assistant() -> MatrixAgent[None]:
    return MatrixAgent(
        localpart="assistant",
        display_name="Assistant",
        model=scripted_model(),
        toolsets=[
            company_tools.gitlab_tools(),
            company_tools.jira_tools(),
            company_tools.confluence_tools(),
        ],
        approval_by="requester",
    )


class Chat:
    def __init__(self, hs: TestHomeserver, alice: MatrixTestClient, room: str) -> None:
        self.hs, self.alice, self.room = hs, alice, room

    async def last(self) -> dict[str, Any]:
        events = await self.alice.messages(self.room)
        mine = [e for e in events if e["sender"] == ASSISTANT and e["type"] == "m.room.message"]
        return mine[-1]

    async def ask(self, tool: str, **args: Any) -> str:
        await self.alice.send(self.room, f"assistant call {tool} {json.dumps(args)}")
        await self.hs.agents_idle()
        return str((await self.last())["content"]["body"])

    async def approve(self) -> str:
        request = await self.last()
        assert "fcs.agent.approval_request" in request["content"]
        await self.alice.send(
            self.room,
            {
                "m.relates_to": {
                    "rel_type": "m.annotation",
                    "event_id": request["event_id"],
                    "key": "✅",
                }
            },
            "m.reaction",
        )
        await self.hs.agents_idle()
        return str((await self.last())["content"]["body"])


async def start(hs: TestHomeserver, fake: FakeCorp, connect: list[str]) -> Chat:
    hs.server.connections.route_to_app(fake.app)
    alice = await hs.login("alice")
    for service in connect:
        await alice.put(f"{ACCOUNT}/{service}", {"token": TOKENS[service]})
    room = await alice.create_room(invite=[ASSISTANT])
    await hs.agents_idle()
    return Chat(hs, alice, room)


def homeserver(database_url: str) -> TestHomeserver:
    return TestHomeserver(
        database_url=database_url,
        agents=[make_assistant()],
        agent_settings={"credentials_key": KEY, "connections": SERVICES},
    )


async def test_the_catalogue_lists_the_example_tools(database_url: str) -> None:
    async with homeserver(database_url) as hs:
        alice = await hs.login("alice")
        [entry] = (await alice.get("/chat/_fcs/v1/agents"))["agents"]
        tools = {t["name"]: t["requires_approval"] for t in entry["tools"]}
        assert tools == {
            "gitlab_my_merge_requests": False,
            "gitlab_merge_request": False,
            "gitlab_comment_on_merge_request": True,
            "gitlab_create_issue": True,
            "jira_search": False,
            "jira_issue": False,
            "jira_comment": True,
            "jira_create_issue": True,
            "confluence_search": False,
            "confluence_page": False,
            "confluence_create_page": True,
        }
        assert entry["approval_by"] == "requester"


async def test_reading_tools(database_url: str) -> None:
    fake = FakeCorp()
    async with homeserver(database_url) as hs:
        chat = await start(hs, fake, ["gitlab", "jira", "confluence"])

        answer = await chat.ask("gitlab_my_merge_requests")
        assert answer == (
            "result: platform/api!12: Cache the session lookups "
            f"({GITLAB}/platform/api/-/merge_requests/12)"
        )
        assert fake.requests[-1]["params"] == {
            "state": "opened",
            "per_page": "20",
            "scope": "assigned_to_me",
        }
        assert fake.requests[-1]["auth"] == "Bearer alice-gitlab-token"

        await chat.ask("gitlab_my_merge_requests", reviewing=True)
        assert fake.requests[-2]["path"] == "/api/v4/user"
        assert fake.requests[-1]["params"]["reviewer_username"] == "alice"
        assert fake.requests[-1]["params"]["scope"] == "all"

        answer = await chat.ask("gitlab_merge_request", project="platform/api", iid=12)
        assert answer.startswith("result: !12 Cache the session lookups [opened] by Bob Brown")
        assert "Saves a query per request." in answer
        # The project's path is sent as one URL-encoded segment.
        assert fake.requests[-1]["raw_path"] == "/api/v4/projects/platform%2Fapi/merge_requests/12"

        answer = await chat.ask("jira_search", jql="assignee = currentUser()")
        assert answer == (
            "result: OPS-7: Roll out the new build [In Progress, Alice Anders]\n"
            "OPS-9: Rotate certificates [?, unassigned]\n(and 1 more)"
        )
        assert fake.requests[-1]["params"]["jql"] == "assignee = currentUser()"
        assert fake.requests[-1]["auth"] == "Bearer alice-jira-token"

        answer = await chat.ask("jira_issue", key="OPS-7")
        assert f"{JIRA}/browse/OPS-7" in answer
        assert "Deploy 2.4 to production." in answer
        assert "Bob Brown: Staging is green." in answer

        answer = await chat.ask("confluence_search", text='say "hi"', space="ENG")
        assert answer == f"result: 123: Release runbook ({WIKI}/display/ENG/Release+runbook)"
        assert fake.requests[-1]["params"]["cql"] == (
            'type = page AND text ~ "say \\"hi\\"" AND space = "ENG"'
        )

        answer = await chat.ask("confluence_page", page_id="123")
        assert answer == (
            "result: Release runbook (space ENG, version 4)\n"
            f"{WIKI}/display/ENG/Release+runbook\n\n"
            "Steps\n- Tag the release\n- Deploy & watch\nAsk #ops if stuck."
        )
        assert {r["host"] for r in fake.requests} == {
            "gitlab.corp.example",
            "jira.corp.example",
            "wiki.corp.example",
        }


async def test_changes_need_the_requesters_approval(database_url: str) -> None:
    fake = FakeCorp()
    async with homeserver(database_url) as hs:
        chat = await start(hs, fake, ["gitlab", "jira", "confluence"])

        for tool, args, answer in [
            (
                "jira_comment",
                {"key": "OPS-7", "text": "Deploying now"},
                f"Commented on OPS-7: {JIRA}/browse/OPS-7",
            ),
            (
                "jira_create_issue",
                {"project": "OPS", "summary": "Renew the cert"},
                f"Created OPS-10: {JIRA}/browse/OPS-10",
            ),
            (
                "gitlab_comment_on_merge_request",
                {"project": "platform/api", "iid": 12, "text": "LGTM"},
                "Commented on platform/api!12.",
            ),
            (
                "gitlab_create_issue",
                {"project": "platform/api", "title": "Flaky test"},
                f"Opened platform/api#31: {GITLAB}/platform/api/-/issues/31",
            ),
            (
                "confluence_create_page",
                {"space": "ENG", "title": "Notes", "text": "First <line>\nsecond\n\nNext"},
                f"Created page 456: {WIKI}/display/ENG/Notes",
            ),
        ]:
            created = len(fake.created)
            request = await chat.ask(tool, **args)
            assert "Assistant wants to run" in request, tool
            assert len(fake.created) == created  # nothing until approved
            assert await chat.approve() == f"result: {answer}"

        kinds = {kind: body for kind, body in fake.created}
        assert kinds["jira-comment"] == {"key": "OPS-7", "body": "Deploying now"}
        assert kinds["jira-issue"]["fields"] == {
            "project": {"key": "OPS"},
            "summary": "Renew the cert",
            "description": "",
            "issuetype": {"name": "Task"},
        }
        assert kinds["mr-note"] == {"project": "platform/api", "iid": 12, "body": "LGTM"}
        assert kinds["gitlab-issue"]["title"] == "Flaky test"
        assert kinds["page"]["body"]["storage"]["value"] == (
            "<p>First &lt;line&gt;<br/>second</p><p>Next</p>"
        )
        assert kinds["page"]["space"] == {"key": "ENG"}


async def test_errors_are_told_to_the_model(database_url: str) -> None:
    fake = FakeCorp()
    async with homeserver(database_url) as hs:
        chat = await start(hs, fake, ["gitlab", "jira"])

        answer = await chat.ask("gitlab_merge_request", project="secret/repo", iid=1)
        assert answer == (
            "result: GitLab says you don't have permission to read merge request !1 in secret/repo."
        )
        answer = await chat.ask("jira_issue", key="OPS-404")
        assert answer == "result: Jira found nothing to read OPS-404 (404): check the name or key."

        # Confluence isn't connected: Alice is asked to connect it, and nothing is sent.
        sent = len(fake.requests)
        answer = await chat.ask("confluence_search", text="runbook")
        notice = (await chat.last())["content"]
        assert notice["fcs.agent"]["status"] == "needs_connection"
        assert notice["fcs.agent"]["services"] == ["confluence"]
        assert "Connections" in answer
        assert len(fake.requests) == sent
