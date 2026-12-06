"""Runs agents: listens to new events, evaluates triggers, runs Pydantic AI, replies.

* Jobs for the same agent and room run one at a time, in order; different rooms
  run in parallel up to ``max_concurrency``.
* Runs that stop on tools needing approval are stored in the database and resume
  when someone with enough power reacts ✅ (or ❌ to deny) to the approval message.
* Every run is recorded in ``agent_runs`` with token usage.
* Agents that run on people's own providers (``credentials="user"``) use the
  provider of the person who asked; people who haven't set one up get a notice
  (at most hourly per agent and room) instead of an answer.
* Agents with ``connections`` need the asker to have connected those company
  services; tools act with the asker's token (``ctx.deps.connection``). Missing
  or refused connections stop the run with a notice asking them to connect.

Agent jobs run in the process that persisted the triggering event. With several
workers, per-room ordering holds per worker only (see the plan, Phase 4).
"""

from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from pydantic_ai import DeferredToolRequests, DeferredToolResults, ToolDenied
from pydantic_ai.messages import ModelMessagesTypeAdapter
from sqlalchemy import delete, select, update

from fast_chat_server.agents.agent import MatrixAgent
from fast_chat_server.agents.artifacts import parse_artifact
from fast_chat_server.agents.context import AgentContext, RoomHandle
from fast_chat_server.agents.documents import documents_context, referenced_artifacts
from fast_chat_server.agents.formatting import markdown_content
from fast_chat_server.agents.history import message_text, thread_root, to_model_messages
from fast_chat_server.agents.triggers import Trigger, TriggerInput
from fast_chat_server.core.auth_rules import get_user_power_level
from fast_chat_server.core.ids import UserID
from fast_chat_server.core.room_versions import get_room_version
from fast_chat_server.errors import MatrixError
from fast_chat_server.services.connections import ConnectionNeeded
from fast_chat_server.services.events import visible_event
from fast_chat_server.services.llm_providers import LlmProvider
from fast_chat_server.services.serialize import EventSerializer
from fast_chat_server.services.util import now_ms
from fast_chat_server.storage.models import AgentPendingApproval, AgentRun, Event, User

if TYPE_CHECKING:
    from fast_chat_server.app import MatrixServer

logger = logging.getLogger(__name__)

APPROVE_KEYS = {"✅", "✔️", "👍", "approve", "approved", "yes"}
DENY_KEYS = {"❌", "✖️", "👎", "deny", "denied", "no"}
MAX_CONCURRENCY = 8
# At startup, runs still "running" after this long were interrupted (a crash or a
# kill) and are marked failed. Other workers' live runs are younger than this.
STALE_RUN_MS = 30 * 60 * 1000
# People without a provider are told so at most this often, per agent and room.
NEEDS_PROVIDER_NOTICE_MS = 60 * 60 * 1000


@dataclass
class _Job:
    agent: MatrixAgent[Any]
    room_id: str
    event: dict[str, Any]
    prompt_trigger: Trigger | None = None
    # Resume after approval:
    pending: AgentPendingApproval | None = None
    approved: bool = False
    decided_by: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    # The model this run uses (the agent's, or the requester's own).
    model_name: str | None = None


class AgentRuntime:
    def __init__(self, server: MatrixServer, *, max_concurrency: int = MAX_CONCURRENCY) -> None:
        self.server = server
        self.agents: dict[str, MatrixAgent[Any]] = {}
        self._pending_registration: list[MatrixAgent[Any]] = []
        self._locks: defaultdict[tuple[str, str], asyncio.Lock] = defaultdict(asyncio.Lock)
        self._semaphore = asyncio.Semaphore(max_concurrency)
        self._recent: defaultdict[tuple[str, str], deque[float]] = defaultdict(deque)
        self._tasks: set[asyncio.Task[None]] = set()
        self._running = False

        from fast_chat_server.agents.api import router

        server.add_fcs_router(router)
        server.on_startup(self._startup)
        server.on_shutdown(self._shutdown)
        server.add_event_listener(self._on_event)

    # --- registration ------------------------------------------------------------------

    def register(self, agent: MatrixAgent[Any]) -> MatrixAgent[Any]:
        user_id = f"@{agent.localpart}:{self.server.settings.server_name}"
        if user_id in self.agents:
            raise ValueError(f"agent {user_id} is already registered")
        if self._running and self.uses_user_credentials(agent):
            self._check_user_credentials()
        if self._running:
            self._check_connections(agent)
        agent.user_id = user_id
        self.agents[user_id] = agent
        if self._running:
            self._spawn(self._provision(agent))
        return agent

    async def _provision(self, agent: MatrixAgent[Any]) -> None:
        async with self.server.transaction() as session:
            user_id = await self.server.auth.ensure_local_user(
                session, agent.localpart, display_name=agent.display_name, user_type="agent"
            )
            user = await session.get(User, user_id)
            assert user is not None
            user.user_type = "agent"
            user.display_name = agent.display_name
            if agent.avatar_url:
                user.avatar_url = agent.avatar_url

    def uses_user_credentials(self, agent: MatrixAgent[Any]) -> bool:
        """Whether the agent runs on the provider of the person asking."""
        return (agent.credentials or self.server.settings.agents.credentials) == "user"

    def _check_user_credentials(self) -> None:
        if not self.server.llm.available:
            raise RuntimeError(
                'an agent runs on people\'s own providers (credentials="user"): set '
                "agents.credentials_key (FCS_AGENTS__CREDENTIALS_KEY, e.g. from "
                "`openssl rand -base64 32`) so their API keys can be stored"
            )

    def _check_connections(self, agent: MatrixAgent[Any]) -> None:
        configured = self.server.connections.services
        unknown = [s for s in agent.connections if s not in configured]
        if unknown:
            raise RuntimeError(
                f"agent {agent.localpart} needs connections {', '.join(unknown)}, which "
                "aren't in agents.connections (FCS_AGENTS__CONNECTIONS)"
            )

    async def _startup(self, _server: MatrixServer) -> None:
        if any(self.uses_user_credentials(a) for a in self.agents.values()):
            self._check_user_credentials()
        for agent in self.agents.values():
            self._check_connections(agent)
        for agent in self.agents.values():
            await self._provision(agent)
        await self._fail_interrupted_runs()
        self._running = True

    async def _fail_interrupted_runs(self) -> None:
        """Runs left "running" by a process that stopped without finishing them."""
        now = now_ms()
        async with self.server.transaction() as session:
            await session.execute(
                update(AgentRun)
                .where(AgentRun.status == "running", AgentRun.created_ts < now - STALE_RUN_MS)
                .values(status="error", error="interrupted", finished_ts=now)
            )

    async def _shutdown(self, _server: MatrixServer) -> None:
        self._running = False
        for task in list(self._tasks):
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    def _spawn(self, coro: Any) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def wait_idle(self, timeout: float = 10.0) -> None:
        """Wait until no agent work is in flight (useful in tests)."""
        deadline = time.monotonic() + timeout
        while pending := [t for t in self._tasks if not t.done()]:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("agents still busy")
            # asyncio.wait always yields to the loop (finished tasks are removed
            # from _tasks by a callback the loop has to run).
            await asyncio.wait(pending, timeout=remaining)

    # --- dispatch ----------------------------------------------------------------------

    def _on_event(self, event: dict[str, Any]) -> None:
        if self._running and self.agents:
            self._spawn(self._dispatch(event))

    async def _dispatch(self, event: dict[str, Any]) -> None:
        try:
            await self._dispatch_inner(event)
        except Exception:
            logger.exception("agent dispatch failed for %s", event.get("event_id"))

    async def _dispatch_inner(self, event: dict[str, Any]) -> None:
        room_id = str(event["room_id"])
        sender = str(event["sender"])
        event_type = event.get("type")

        # Invites to agents.
        if event_type == "m.room.member" and event.get("state_key") in self.agents:
            agent = self.agents[str(event["state_key"])]
            if (
                event["content"].get("membership") == "invite"
                and agent.auto_join
                and agent.room_allowed(room_id)
                and self._sender_trusted(agent, sender)
            ):
                assert agent.user_id is not None
                await self.server.rooms.join(agent.user_id, room_id)
            return

        if sender in self.agents:
            return  # never react to agents (including ourselves)

        is_response = event_type == "m.reaction" or (
            event_type == "m.room.message" and self._reply_target(event) is not None
        )
        if is_response and await self._maybe_handle_approval(event):
            return
        if parse_artifact(event) is not None:
            # A document version (someone saving an edit) isn't a request: agents
            # see it in the history and their instructions when next asked.
            return

        async with self.server.db.read() as session:
            state = await self.server.events.current_state(session, room_id)
        joined = [
            k
            for (t, k), e in state.items()
            if t == "m.room.member" and e["content"].get("membership") == "join"
        ]
        for user_id, agent in self.agents.items():
            if user_id not in joined or not agent.room_allowed(room_id):
                continue
            if not self._sender_trusted(agent, sender):
                continue
            data = TriggerInput(
                event=event,
                agent_user_id=user_id,
                agent_display_name=agent.display_name,
                joined_members=len(joined),
            )
            trigger = next((t for t in agent.triggers if t.matches(data)), None)
            if trigger is None:
                continue
            if not self._rate_ok(agent, room_id):
                logger.warning("agent %s rate limited in %s", user_id, room_id)
                continue
            await self._run_serialized(
                _Job(agent=agent, room_id=room_id, event=event, prompt_trigger=trigger)
            )

    def _sender_trusted(self, agent: MatrixAgent[Any], sender: str) -> bool:
        local = UserID.parse(sender).server_name == self.server.settings.server_name
        return local or agent.trust_remote_users

    def _rate_ok(self, agent: MatrixAgent[Any], room_id: str) -> bool:
        assert agent.user_id is not None
        window = self._recent[(agent.user_id, room_id)]
        now = time.monotonic()
        while window and now - window[0] > 60:
            window.popleft()
        if len(window) >= agent.max_runs_per_minute:
            return False
        window.append(now)
        return True

    @staticmethod
    def _reply_target(event: dict[str, Any]) -> str | None:
        relates = event.get("content", {}).get("m.relates_to")
        if not isinstance(relates, dict):
            return None
        if relates.get("rel_type") == "m.annotation":
            target = relates.get("event_id")
        elif relates.get("rel_type") == "m.thread" and relates.get("is_falling_back") is True:
            # A plain message in a thread: m.in_reply_to only points at the latest
            # thread event for clients without thread support. Not a reply.
            return None
        else:
            target = (relates.get("m.in_reply_to") or {}).get("event_id")
        return target if isinstance(target, str) else None

    async def _run_serialized(self, job: _Job) -> None:
        assert job.agent.user_id is not None
        async with self._locks[(job.agent.user_id, job.room_id)], self._semaphore:
            if job.pending is not None:
                await self._resume(job)
            else:
                await self._run(job)

    # --- approvals ---------------------------------------------------------------------

    async def _maybe_handle_approval(self, event: dict[str, Any]) -> bool:
        target = self._reply_target(event)
        if target is None:
            return False
        async with self.server.db.read() as session:
            pending = await session.get(AgentPendingApproval, target)
        if pending is None:
            return False
        content = event.get("content", {})
        if event.get("type") == "m.reaction":
            key = str(content.get("m.relates_to", {}).get("key", "")).strip()
        else:
            key = (message_text(event) or "").strip().lower()
        if key in APPROVE_KEYS:
            approved = True
        elif key in DENY_KEYS:
            approved = False
        else:
            return False
        agent = self.agents.get(pending.agent_user_id)
        if agent is None:
            return False

        sender = str(event["sender"])
        if not self._sender_trusted(agent, sender):
            logger.info("%s may not decide approval %s: remote user", sender, target)
            return True
        async with self.server.db.read() as session:
            room = await self.server.events.get_room(session, pending.room_id)
            state = await self.server.events.current_state(session, pending.room_id)
        level = get_user_power_level(state, sender, get_room_version(room.room_version))
        if agent.approval_by == "requester":
            # The tools act with the requester's access: only they approve. Others
            # who could approve may still deny.
            allowed = sender == pending.requester or (
                not approved and level >= agent.approval_power_level
            )
        else:
            allowed = level >= agent.approval_power_level or (
                not approved and sender == pending.requester
            )
        if not allowed:
            logger.info("%s may not decide approval %s", sender, target)
            return True

        # Claim the approval exactly once.
        async with self.server.transaction() as session:
            result = await session.execute(
                delete(AgentPendingApproval).where(AgentPendingApproval.approval_event_id == target)
            )
        if getattr(result, "rowcount", 0) != 1:
            return True
        await self._run_serialized(
            _Job(
                agent=agent,
                room_id=pending.room_id,
                event=event,
                pending=pending,
                approved=approved,
                decided_by=sender,
            )
        )
        return True

    # --- running -----------------------------------------------------------------------

    async def _names(self, room_id: str) -> dict[str, str]:
        async with self.server.db.read() as session:
            state = await self.server.events.current_state(session, room_id)
        return {
            k: str(e["content"].get("displayname") or k)
            for (t, k), e in state.items()
            if t == "m.room.member"
        }

    async def _history(
        self, agent: MatrixAgent[Any], room_id: str, trigger: dict[str, Any], root: str | None
    ) -> list[dict[str, Any]]:
        """Messages up to and including the trigger: the thread if there is one."""
        async with self.server.db.read() as session:
            trigger_row = await session.get(Event, trigger["event_id"])
            assert trigger_row is not None
            rows = list(
                (
                    await session.execute(
                        select(Event)
                        .where(
                            Event.room_id == room_id,
                            Event.type == "m.room.message",
                            visible_event(),
                            Event.stream_ordering <= trigger_row.stream_ordering,
                        )
                        .order_by(Event.stream_ordering.desc())
                        .limit(agent.history_limit * 4)
                    )
                ).scalars()
            )
            events = await EventSerializer().serialize(session, list(reversed(rows)))
        if root is not None:
            events = [e for e in events if e["event_id"] == root or thread_root(e) == root]
        else:
            events = [e for e in events if thread_root(e) is None]
        return events[-agent.history_limit :]

    def _reply_relation(
        self, agent: MatrixAgent[Any], trigger: dict[str, Any], joined_members: int
    ) -> tuple[dict[str, Any] | None, str | None]:
        root = thread_root(trigger)
        mode = agent.reply_mode
        if mode == "auto":
            mode = "message" if joined_members <= 2 and root is None else "thread"
        if mode == "thread":
            root = root or str(trigger["event_id"])
            return (
                {
                    "rel_type": "m.thread",
                    "event_id": root,
                    "is_falling_back": True,
                    "m.in_reply_to": {"event_id": trigger["event_id"]},
                },
                root,
            )
        if mode == "reply":
            return {"m.in_reply_to": {"event_id": trigger["event_id"]}}, root
        if root is not None:  # stay in the thread the message came from
            return (
                {
                    "rel_type": "m.thread",
                    "event_id": root,
                    "is_falling_back": True,
                    "m.in_reply_to": {"event_id": trigger["event_id"]},
                },
                root,
            )
        return None, None

    async def _start_run(
        self,
        agent: MatrixAgent[Any],
        room_id: str,
        trigger_id: str,
        requester: str,
        *,
        model: str | None,
        paid_by: str,
    ) -> str:
        run_id = secrets.token_hex(8)
        async with self.server.transaction() as session:
            session.add(
                AgentRun(
                    run_id=run_id,
                    agent_user_id=agent.user_id,
                    room_id=room_id,
                    trigger_event_id=trigger_id,
                    requester=requester,
                    status="running",
                    model=model,
                    paid_by=paid_by,
                    created_ts=now_ms(),
                )
            )
        return run_id

    async def _finish_run(
        self,
        run_id: str,
        status: str,
        usage: Any = None,
        error: str | None = None,
        *,
        started: float | None = None,
    ) -> None:
        """Record the end of a run, or of the part before an approval wait.

        ``started`` is the ``time.monotonic()`` at which this part began: the
        run's ``active_ms`` adds up the parts, so a human's wait isn't counted.
        """
        async with self.server.transaction() as session:
            run = await session.get(AgentRun, run_id)
            if run is None:
                return
            run.status = status
            run.error = error
            run.finished_ts = now_ms()
            if started is not None:
                run.active_ms = (run.active_ms or 0) + int((time.monotonic() - started) * 1000)
            metrics = self.server.metrics
            agent = run.agent_user_id
            if status == "awaiting_approval":
                metrics.agent_approvals.labels(agent).inc()
            else:
                metrics.agent_runs.labels(agent, status).inc()
                metrics.agent_duration.labels(agent).observe((run.active_ms or 0) / 1000)
            if usage is not None:
                input_tokens = int(getattr(usage, "input_tokens", 0) or 0)
                output_tokens = int(getattr(usage, "output_tokens", 0) or 0)
                metrics.agent_tokens.labels(agent, "input").inc(input_tokens)
                metrics.agent_tokens.labels(agent, "output").inc(output_tokens)
                run.input_tokens += input_tokens
                run.output_tokens += output_tokens
                run.requests += int(getattr(usage, "requests", 0) or 0)
                run.tool_calls += int(getattr(usage, "tool_calls", 0) or 0)

    async def _context(
        self,
        agent: MatrixAgent[Any],
        room_id: str,
        event: dict[str, Any],
        sender: str,
        run_id: str,
        relation: dict[str, Any] | None = None,
    ) -> AgentContext[Any]:
        assert agent.user_id is not None
        ctx: AgentContext[Any] = AgentContext(
            server=self.server,
            agent=agent,
            room=RoomHandle(self.server, room_id, agent.user_id),
            event=event,
            sender=sender,
            run_id=run_id,
            reply_relation=relation,
        )
        ctx.app = await agent.build_app_deps(ctx)
        return ctx

    def _run_instructions(
        self, agent: MatrixAgent[Any], room_name: str | None, sender: str, names: dict[str, str]
    ) -> str:
        where = f'the Matrix chat room "{room_name}"' if room_name else "a Matrix chat room"
        return (
            f"You are {agent.display_name} ({agent.user_id}), taking part in {where}. "
            f"Messages from people are prefixed with their name. You are answering "
            f"{names.get(sender, sender)} ({sender}). Reply with the message text only."
        )

    async def _instructions(
        self,
        agent: MatrixAgent[Any],
        ctx: AgentContext[Any],
        room_name: str | None,
        sender: str,
        names: dict[str, str],
        history_events: list[dict[str, Any]] | None = None,
    ) -> str:
        """The per-run instructions, with the room's documents for ``artifacts`` agents."""
        text = self._run_instructions(agent, room_name, sender, names)
        if agent.artifacts:
            referenced = referenced_artifacts(history_events or [])
            text += "\n\n" + await documents_context(ctx.room, names, referenced)
        return text

    async def _provider_of(self, user_id: str) -> LlmProvider | None:
        if UserID.parse(user_id).server_name != self.server.settings.server_name:
            return None  # people on other servers set up providers there, not here
        return await self.server.llm.load(user_id)

    @staticmethod
    def _notice_relation(
        event: dict[str, Any], relation: dict[str, Any] | None
    ) -> dict[str, Any] | None:
        """Notices go where they asked: a reply, not a new thread they might not open."""
        if thread_root(event) is not None:
            return relation
        return {"m.in_reply_to": {"event_id": event["event_id"]}}

    async def _ask_for_provider(
        self,
        agent: MatrixAgent[Any],
        room_id: str,
        user_id: str,
        relation: dict[str, Any] | None,
        names: dict[str, str],
        *,
        always: bool = False,
    ) -> None:
        """Tell someone the agent needs their own provider (at most hourly per room)."""
        assert agent.user_id is not None
        if not always and not await self.server.bus.cache.add(
            f"agents:needs_provider:{agent.user_id}:{room_id}:{user_id}",
            b"1",
            NEEDS_PROVIDER_NOTICE_MS,
        ):
            return
        if UserID.parse(user_id).server_name != self.server.settings.server_name:
            body = (
                f"{names.get(user_id, user_id)}: {agent.display_name} runs on each "
                f"person's own AI provider, which only people on "
                f"{self.server.settings.server_name} can set up."
            )
        else:
            body = (
                f"{names.get(user_id, user_id)}: {agent.display_name} runs on your own AI "
                f"provider. Set one up in your settings (AI provider) to use it."
            )
        await self._send(
            agent,
            room_id,
            body,
            relation,
            {"status": "needs_provider", "user": user_id},
            notice=True,
            extra={"m.mentions": {"user_ids": [user_id]}},
        )

    async def _ask_to_connect(
        self,
        agent: MatrixAgent[Any],
        room_id: str,
        user_id: str,
        service_ids: list[str],
        reason: str,
        relation: dict[str, Any] | None,
        names: dict[str, str],
        *,
        always: bool = False,
    ) -> None:
        """Tell someone the agent needs their connection to company services (at most
        hourly per agent and room, unless ``always``)."""
        assert agent.user_id is not None
        if not always and not await self.server.bus.cache.add(
            f"agents:needs_connection:{agent.user_id}:{room_id}:{user_id}:{','.join(service_ids)}",
            b"1",
            NEEDS_PROVIDER_NOTICE_MS,
        ):
            return
        connections = self.server.connections
        services = " and ".join(connections.name_of(s) for s in service_ids)
        who = names.get(user_id, user_id)
        if reason == "remote":
            body = (
                f"{who}: {agent.display_name} uses {services} with each person's own "
                f"account, which only people on {self.server.settings.server_name} can "
                f"connect."
            )
        elif reason == "refused":
            body = (
                f"{who}: {services} refused your token (it may have expired or been "
                f"revoked). Connect it again in your settings (Connections)."
            )
        elif reason == "unreadable":
            body = (
                f"{who}: your saved {services} token can't be used any more. Connect it "
                f"again in your settings (Connections)."
            )
        else:
            body = (
                f"{who}: {agent.display_name} works with {services} as you. Connect "
                f"your account in your settings (Connections) to use it."
            )
        await self._send(
            agent,
            room_id,
            body,
            relation,
            {
                "status": "needs_connection",
                "user": user_id,
                "services": service_ids,
                "reason": reason,
            },
            notice=True,
            extra={"m.mentions": {"user_ids": [user_id]}},
        )

    async def _run(self, job: _Job) -> None:
        agent, room_id, event = job.agent, job.room_id, job.event
        assert agent.user_id is not None
        sender = str(event["sender"])
        names = await self._names(room_id)
        joined = await RoomHandle(self.server, room_id, agent.user_id).members()
        relation, root = self._reply_relation(agent, event, len(joined))
        provider: LlmProvider | None = None
        if self.uses_user_credentials(agent):
            provider = await self._provider_of(sender)
            if provider is None:
                await self._ask_for_provider(
                    agent, room_id, sender, self._notice_relation(event, relation), names
                )
                return
        if agent.connections:
            connected = await self.server.connections.connected(sender)
            missing = [s for s in agent.connections if s not in connected]
            if missing:
                local = UserID.parse(sender).server_name == self.server.settings.server_name
                await self._ask_to_connect(
                    agent,
                    room_id,
                    sender,
                    missing,
                    "missing" if local else "remote",
                    self._notice_relation(event, relation),
                    names,
                )
                return
        job.model_name = provider.model if provider else agent.model_name
        run_id = await self._start_run(
            agent,
            room_id,
            str(event["event_id"]),
            sender,
            model=job.model_name,
            paid_by="user" if provider else "server",
        )
        started = time.monotonic()
        await self.server.typing.set_typing(room_id, agent.user_id, True, 60_000)
        try:
            history_events = await self._history(agent, room_id, event, root)
            history = to_model_messages(history_events, agent.user_id, names)
            if job.prompt_trigger is not None and history:
                body = message_text(event) or ""
                data = TriggerInput(
                    event=event,
                    agent_user_id=agent.user_id,
                    agent_display_name=agent.display_name,
                    joined_members=len(joined),
                )
                stripped = job.prompt_trigger.strip(body, data)
                if stripped != body:
                    history = to_model_messages(
                        [
                            *history_events[:-1],
                            {**event, "content": {**event["content"], "body": stripped}},
                        ],
                        agent.user_id,
                        names,
                    )
            ctx = await self._context(agent, room_id, event, sender, run_id, relation)
            room_name = (await ctx.room.state("m.room.name") or {}).get("name")
            prompt = None
            if message_text(event) is None or not history:
                # Not a message (on.event triggers): it isn't in the history, so
                # describe it to the model. Always, even when the history ends with
                # an unanswered message.
                prompt = "Event received: " + json.dumps(
                    {k: event.get(k) for k in ("type", "sender", "state_key", "content")}
                )
            result: Any = await agent.agent.run(
                prompt,
                message_history=history,
                model=self.server.llm.build_model(provider) if provider else None,
                deps=ctx,
                output_type=[str, DeferredToolRequests],
                instructions=await self._instructions(
                    agent, ctx, room_name, sender, names, history_events
                ),
                toolsets=agent.extra_toolsets() or None,
                usage_limits=agent.usage_limits,
                capabilities=self.server.tracing.agent_capabilities(),
                metadata={"fcs.run_id": run_id, "matrix.room_id": room_id},
            )
            await self._handle_output(job, run_id, result, relation, root, sender, started=started)
        except asyncio.CancelledError:
            await self._finish_run(run_id, "error", error="cancelled", started=started)
            raise
        except Exception as exc:
            if await self._connection_needed(exc, job, run_id, sender, relation, started):
                return
            logger.exception("agent %s failed in %s", agent.user_id, room_id)
            await self._finish_run(run_id, "error", error=repr(exc), started=started)
            await self._send(
                agent,
                room_id,
                "Sorry, something went wrong while answering.",
                relation,
                {"run_id": run_id, "status": "error"},
                notice=True,
                model=job.model_name,
            )
        finally:
            await self.server.typing.set_typing(room_id, agent.user_id, False, 0)

    async def _resume(self, job: _Job) -> None:
        pending = job.pending
        assert pending is not None
        agent = job.agent
        assert agent.user_id is not None
        calls = json.loads(pending.calls_json)
        decided_by = job.decided_by or ""
        results = DeferredToolResults(
            approvals={
                c["tool_call_id"]: True
                if job.approved
                else ToolDenied(f"The tool call was denied by {decided_by}.")
                for c in calls
            }
        )
        relation = None
        if pending.thread_root:
            relation = {
                "rel_type": "m.thread",
                "event_id": pending.thread_root,
                "is_falling_back": True,
                "m.in_reply_to": {"event_id": pending.approval_event_id},
            }
        else:
            relation = {"m.in_reply_to": {"event_id": pending.approval_event_id}}
        async with self.server.db.read() as session:
            trigger_row = await session.get(Event, pending.trigger_event_id)
            trigger = (
                (await EventSerializer().serialize(session, [trigger_row]))[0]
                if trigger_row
                else job.event
            )
        run_id = pending.run_id
        provider: LlmProvider | None = None
        job.model_name = agent.model_name
        if self.uses_user_credentials(agent):
            # Still on the requester's provider, whoever approved.
            provider = await self._provider_of(pending.requester)
            if provider is None:
                await self._finish_run(run_id, "error", error="no provider")
                names = await self._names(job.room_id)
                await self._ask_for_provider(
                    agent, job.room_id, pending.requester, relation, names, always=True
                )
                return
            job.model_name = provider.model
        started = time.monotonic()
        await self.server.typing.set_typing(job.room_id, agent.user_id, True, 60_000)
        try:
            ctx = await self._context(
                agent, job.room_id, trigger, pending.requester, run_id, relation
            )
            ctx.approved_by = decided_by  # type: ignore[attr-defined]
            names = await self._names(job.room_id)
            room_name = (await ctx.room.state("m.room.name") or {}).get("name")
            history = ModelMessagesTypeAdapter.validate_json(pending.messages_json)
            result: Any = await agent.agent.run(
                message_history=history,
                deferred_tool_results=results,
                model=self.server.llm.build_model(provider) if provider else None,
                deps=ctx,
                output_type=[str, DeferredToolRequests],
                # The same per-run instructions as the first part of the run.
                instructions=await self._instructions(
                    agent, ctx, room_name, pending.requester, names
                ),
                toolsets=agent.extra_toolsets() or None,
                usage_limits=agent.usage_limits,
                capabilities=self.server.tracing.agent_capabilities(),
                metadata={"fcs.run_id": run_id, "matrix.room_id": job.room_id},
            )
            await self._handle_output(
                job,
                run_id,
                result,
                relation,
                pending.thread_root,
                pending.requester,
                trigger=trigger,
                started=started,
            )
        except asyncio.CancelledError:
            # Shutting down: put the approval back, so the run can be decided (and
            # resumed) again after the restart.
            await self._restore_approval(pending, started)
            raise
        except Exception as exc:
            if await self._connection_needed(
                exc, job, run_id, pending.requester, relation, started
            ):
                return
            logger.exception("agent %s failed resuming %s", agent.user_id, run_id)
            await self._finish_run(run_id, "error", error=repr(exc), started=started)
            await self._send(
                agent,
                job.room_id,
                "Sorry, something went wrong while answering.",
                relation,
                {"run_id": run_id, "status": "error"},
                notice=True,
                model=job.model_name,
            )
        finally:
            await self.server.typing.set_typing(job.room_id, agent.user_id, False, 0)

    async def _connection_needed(
        self,
        exc: BaseException,
        job: _Job,
        run_id: str,
        requester: str,
        relation: dict[str, Any] | None,
        started: float,
    ) -> bool:
        """If a tool stopped because the requester needs to connect a service, end the
        run and ask them to. False for any other failure."""
        needed = _find_connection_needed(exc)
        if needed is None:
            return False
        await self._finish_run(
            run_id,
            "error",
            error=f"needs connection {needed.service_id} ({needed.reason})",
            started=started,
        )
        names = await self._names(job.room_id)
        notice_relation = (
            self._notice_relation(job.event, relation) if job.pending is None else relation
        )
        await self._ask_to_connect(
            job.agent,
            job.room_id,
            requester,
            [needed.service_id],
            needed.reason,
            notice_relation,
            names,
            always=True,
        )
        return True

    async def _restore_approval(self, pending: AgentPendingApproval, started: float) -> None:
        try:
            async with self.server.transaction() as session:
                await session.merge(pending)
                run = await session.get(AgentRun, pending.run_id)
                if run is not None:
                    run.status = "awaiting_approval"
                    run.active_ms = (run.active_ms or 0) + int((time.monotonic() - started) * 1000)
        except Exception:
            logger.exception("could not restore approval %s", pending.approval_event_id)

    async def _handle_output(
        self,
        job: _Job,
        run_id: str,
        result: Any,
        relation: dict[str, Any] | None,
        root: str | None,
        requester: str,
        trigger: dict[str, Any] | None = None,
        *,
        started: float | None = None,
    ) -> None:
        agent = job.agent
        output = result.output
        trigger = trigger or job.event
        if isinstance(output, DeferredToolRequests):
            calls: list[dict[str, Any]] = [
                {"tool_call_id": c.tool_call_id, "tool_name": c.tool_name, "args": c.args_as_dict()}
                for c in output.approvals
            ]
            described = "\n".join(
                f"• {c['tool_name']}({', '.join(f'{k}={v!r}' for k, v in c['args'].items())})"
                for c in calls
            )
            if agent.approval_by == "requester":
                names = await self._names(job.room_id)
                who = f"only {names.get(requester, requester)} can approve, as it acts as them"
            else:
                who = f"needs power level {agent.approval_power_level}"
            body = (
                f"{agent.display_name} wants to run:\n{described}\n"
                f"React with ✅ to approve or ❌ to deny ({who})."
            )
            approval_info = {
                "run_id": run_id,
                "status": "awaiting_approval",
                "tools": calls,
                "approve_key": "✅",
                "deny_key": "❌",
                "min_power_level": agent.approval_power_level,
                # "requester": only this user may approve (others with the power
                # level may still deny).
                "approval_by": agent.approval_by,
                "requester": requester,
            }
            event_id = await self._send(
                agent,
                job.room_id,
                body,
                relation,
                {"run_id": run_id, "status": "awaiting_approval"},
                notice=True,
                extra={"fcs.agent.approval_request": approval_info},
                model=job.model_name,
            )
            if not event_id:
                # Nobody could approve a request they can't see.
                await self._finish_run(
                    run_id,
                    "error",
                    result.usage,
                    error="could not send the approval request",
                    started=started,
                )
                return
            async with self.server.transaction() as session:
                session.add(
                    AgentPendingApproval(
                        approval_event_id=event_id,
                        run_id=run_id,
                        agent_user_id=agent.user_id,
                        room_id=job.room_id,
                        requester=requester,
                        trigger_event_id=str(trigger["event_id"]),
                        thread_root=root,
                        messages_json=ModelMessagesTypeAdapter.dump_json(
                            result.all_messages()
                        ).decode(),
                        calls_json=json.dumps(calls),
                        created_ts=now_ms(),
                    )
                )
            await self._finish_run(run_id, "awaiting_approval", result.usage, started=started)
            return
        text = str(output).strip() or "(no answer)"
        await self._send(
            agent,
            job.room_id,
            text,
            relation,
            {"run_id": run_id, "status": "done"},
            model=job.model_name,
            extra=markdown_content(text) if agent.markdown else None,
        )
        await self._finish_run(run_id, "done", result.usage, started=started)

    async def _send(
        self,
        agent: MatrixAgent[Any],
        room_id: str,
        body: str,
        relation: dict[str, Any] | None,
        status: dict[str, Any],
        *,
        notice: bool = False,
        extra: dict[str, Any] | None = None,
        model: str | None = None,
    ) -> str:
        assert agent.user_id is not None
        content: dict[str, Any] = {
            "msgtype": "m.notice" if notice else "m.text",
            "body": body,
            "fcs.agent": {"agent": agent.user_id, "model": model, **status},
            **(extra or {}),
        }
        if relation:
            content["m.relates_to"] = relation
        try:
            return await RoomHandle(self.server, room_id, agent.user_id).send_event(
                "m.room.message", content
            )
        except MatrixError:
            logger.exception("agent %s could not send to %s", agent.user_id, room_id)
            return ""


def _find_connection_needed(exc: BaseException | None) -> ConnectionNeeded | None:
    """The ConnectionNeeded a tool raised, possibly wrapped (exception groups, causes)."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        if isinstance(exc, ConnectionNeeded):
            return exc
        if isinstance(exc, BaseExceptionGroup):
            for inner in exc.exceptions:
                found = _find_connection_needed(inner)
                if found is not None:
                    return found
            return None
        exc = exc.__cause__ or exc.__context__
    return None
