"""The tools and context of agents made with ``MatrixAgent(artifacts=True)``.

The model writes documents with ``create_document`` and ``update_document`` (each
call sends a version, as an artifact, where the answer goes), and reads them with
``read_document``. Its instructions list the room's documents with the text of
their latest versions (those the conversation refers to first), so it works from
people's edits.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic_ai import FunctionToolset, RunContext

from fast_chat_server.agents.artifacts import Artifact, parse_artifact
from fast_chat_server.agents.context import AgentContext, RoomHandle
from fast_chat_server.errors import MatrixError

#: How much document text (characters) goes into a run's instructions.
CONTEXT_CHARS = 30_000

Kind = Literal["markdown", "text", "csv"]

INSTRUCTIONS = (
    "Write documents, reports, plans, tables and anything people will want to keep, "
    "download or edit with create_document (Markdown, plain text or CSV), not in your "
    "message; then answer briefly, without repeating the document. To change a "
    "document, call update_document with its id and the whole new text. People may "
    "edit documents too: always work from the latest version."
)


def document_tools() -> FunctionToolset[AgentContext[Any]]:
    tools: FunctionToolset[AgentContext[Any]] = FunctionToolset()

    @tools.tool
    async def create_document(
        ctx: RunContext[AgentContext[Any]], title: str, content: str, kind: Kind = "markdown"
    ) -> str:
        """Share a new document in the chat, shown in a panel next to it.

        Args:
            title: a short title.
            content: the whole text.
            kind: "markdown", "text" or "csv" (with a header row).
        """
        try:
            artifact = await ctx.deps.send_artifact(content, title=title, kind=kind)
        except (LookupError, ValueError) as exc:
            return f"Not created: {exc}."
        except MatrixError as exc:
            return f"Not created: {exc.error}."
        return f"Shared {artifact.describe()}."

    @tools.tool
    async def update_document(
        ctx: RunContext[AgentContext[Any]],
        document_id: str,
        content: str,
        title: str | None = None,
    ) -> str:
        """Share a new version of a document.

        Args:
            document_id: the document's id.
            content: the whole new text (not just the changes).
            title: a new title, to rename it.
        """
        # People edit one at a time; an agent doesn't save over someone's edit.
        editors = await ctx.deps.room.artifact_editors(document_id)
        if editors:
            who = " and ".join(e.user_id for e in editors)
            return (
                f"Not updated: {who} {'is' if len(editors) == 1 else 'are'} editing this "
                "document right now. Tell them "
                "what you would change, or update it after they've saved."
            )
        try:
            artifact = await ctx.deps.send_artifact(content, title=title, artifact_id=document_id)
        except (LookupError, ValueError) as exc:
            return f"Not updated: {exc}."
        except MatrixError as exc:
            return f"Not updated: {exc.error}."
        return f"Shared {artifact.describe()}."

    @tools.tool
    async def read_document(ctx: RunContext[AgentContext[Any]], document_id: str) -> str:
        """The text of the latest version of a document.

        Args:
            document_id: the document's id.
        """
        artifact = await ctx.deps.room.artifact(document_id)
        if artifact is None:
            return f"There is no document with id {document_id} in this room."
        try:
            text = await ctx.deps.room.read_artifact(artifact)
        except MatrixError as exc:
            return f"Could not read it: {exc.error}."
        return f"{artifact.describe()}:\n\n{text}"

    return tools


def referenced_artifacts(events: Iterable[Mapping[str, Any]]) -> list[str]:
    """Ids of the artifacts these messages share, most recent first."""
    ids: list[str] = []
    for event in reversed(list(events)):
        artifact = parse_artifact(dict(event))
        if artifact is not None and artifact.id not in ids:
            ids.append(artifact.id)
    return ids


async def documents_context(
    room: RoomHandle,
    names: Mapping[str, str],
    referenced: Iterable[str] = (),
    budget: int = CONTEXT_CHARS,
) -> str:
    """The instructions part about the room's documents: each latest version, with
    its text while the budget lasts (documents the conversation shares first, then
    the most recently changed)."""
    artifacts = await room.artifacts()
    if not artifacts:
        return INSTRUCTIONS
    order = {artifact_id: i for i, artifact_id in enumerate(referenced)}
    artifacts.sort(key=lambda a: order.get(a.id, len(order)))
    parts = [INSTRUCTIONS, "", "Documents in this room (latest versions):"]
    for artifact in artifacts:
        header = _header(artifact, names)
        editors = await room.artifact_editors(artifact.id)
        if editors:
            who = " and ".join(names.get(e.user_id, e.user_id) for e in editors)
            header += f" (being edited by {who} right now: don't update it)"
        text: str | None = None
        if budget > 0:
            try:
                text = await room.read_artifact(artifact)
            except MatrixError:
                text = None
        if text is not None and len(text) <= budget:
            budget -= len(text)
            body = text.rstrip("\n")
            parts.append(f'<document id="{artifact.id}">\n{header}\n\n{body}\n</document>')
        else:
            parts.append(f"- {header} (read it with read_document)")
    return "\n".join(parts)


def _header(artifact: Artifact, names: Mapping[str, str]) -> str:
    who = names.get(artifact.sender, artifact.sender)
    return f"{artifact.describe()}, last changed by {who}"
