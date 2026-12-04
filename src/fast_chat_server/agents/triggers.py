"""When an agent should respond. Triggers are cheap checks (no LLM call)."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class TriggerInput:
    event: dict[str, Any]
    agent_user_id: str
    agent_display_name: str
    joined_members: int

    @property
    def body(self) -> str:
        body = self.event.get("content", {}).get("body")
        return body if isinstance(body, str) else ""

    @property
    def is_message(self) -> bool:
        return self.event.get("type") == "m.room.message"


class Trigger:
    description = "custom"

    def matches(self, data: TriggerInput) -> bool:
        raise NotImplementedError

    def strip(self, body: str, data: TriggerInput) -> str:
        """The prompt to give the model (e.g. without the command prefix)."""
        return body


class Mention(Trigger):
    description = "mention"

    def matches(self, data: TriggerInput) -> bool:
        if not data.is_message:
            return False
        mentions = data.event.get("content", {}).get("m.mentions", {})
        if isinstance(mentions, dict) and data.agent_user_id in (mentions.get("user_ids") or []):
            return True
        body = data.body.lower()
        localpart = data.agent_user_id[1:].split(":", 1)[0].lower()
        names = {data.agent_user_id.lower(), f"@{localpart}", data.agent_display_name.lower()}
        return any(
            name and re.search(rf"(?<![\w@]){re.escape(name)}(?!\w)", body) for name in names
        )


class DirectMessage(Trigger):
    """Any message in a room where the agent and one other person are the only members."""

    description = "direct message"

    def matches(self, data: TriggerInput) -> bool:
        return data.is_message and data.joined_members == 2


class Command(Trigger):
    def __init__(self, prefix: str) -> None:
        self.prefix = prefix
        self.description = f"command {prefix}"

    def matches(self, data: TriggerInput) -> bool:
        body = data.body.strip()
        return data.is_message and (body == self.prefix or body.startswith(self.prefix + " "))

    def strip(self, body: str, data: TriggerInput) -> str:
        return body.strip()[len(self.prefix) :].strip() or body


class AnyMessage(Trigger):
    description = "every message"

    def matches(self, data: TriggerInput) -> bool:
        return data.is_message


class EventPredicate(Trigger):
    def __init__(self, event_type: str, predicate: Callable[[dict[str, Any]], bool] | None) -> None:
        self.event_type = event_type
        self.predicate = predicate
        self.description = f"event {event_type}"

    def matches(self, data: TriggerInput) -> bool:
        if data.event.get("type") != self.event_type:
            return False
        return self.predicate(data.event) if self.predicate else True


class on:
    """Trigger constructors: ``triggers=[on.mention(), on.direct_message()]``."""

    @staticmethod
    def mention() -> Trigger:
        return Mention()

    @staticmethod
    def direct_message() -> Trigger:
        return DirectMessage()

    @staticmethod
    def command(prefix: str) -> Trigger:
        return Command(prefix)

    @staticmethod
    def message() -> Trigger:
        return AnyMessage()

    @staticmethod
    def event(
        event_type: str, predicate: Callable[[dict[str, Any]], bool] | None = None
    ) -> Trigger:
        return EventPredicate(event_type, predicate)
