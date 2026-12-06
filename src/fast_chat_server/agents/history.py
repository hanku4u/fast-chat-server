"""Matrix room messages → Pydantic AI message history."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, UserPromptPart

from fast_chat_server.agents.artifacts import parse_artifact


def message_text(event: Mapping[str, Any]) -> str | None:
    if event.get("type") != "m.room.message":
        return None
    body = event.get("content", {}).get("body")
    return body if isinstance(body, str) and body else None


def thread_root(event: Mapping[str, Any]) -> str | None:
    relates = event.get("content", {}).get("m.relates_to")
    if isinstance(relates, dict) and relates.get("rel_type") == "m.thread":
        root = relates.get("event_id")
        return root if isinstance(root, str) else None
    return None


def to_model_messages(
    events: Sequence[Mapping[str, Any]], agent_user_id: str, names: Mapping[str, str]
) -> list[ModelMessage]:
    """Other people's messages become user prompts ("Name: text"); the agent's own
    messages become model responses. Consecutive messages from the same side are
    merged, so requests and responses alternate (some providers require that)."""
    history: list[ModelMessage] = []
    for event in events:
        text = message_text(event)
        if text is None:
            continue
        artifact = parse_artifact(dict(event))
        if artifact is not None:  # its text is in the instructions, or read_document
            text = f"[shared {artifact.describe()}]"
        sender = str(event.get("sender"))
        if sender == agent_user_id:
            part: Any = TextPart(content=text)
            if history and isinstance(history[-1], ModelResponse):
                history[-1] = ModelResponse(parts=[*history[-1].parts, part])
            else:
                history.append(ModelResponse(parts=[part]))
        else:
            prompt = UserPromptPart(content=f"{names.get(sender, sender)}: {text}")
            if history and isinstance(history[-1], ModelRequest):
                history[-1] = ModelRequest(parts=[*history[-1].parts, prompt])
            else:
                history.append(ModelRequest(parts=[prompt]))
    # A conversation must start with a request.
    while history and isinstance(history[0], ModelResponse):
        history.pop(0)
    return history
