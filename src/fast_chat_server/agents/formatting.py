"""Markdown in agent messages: the HTML ``formatted_body`` Matrix clients render.

Models answer in Markdown. Messages keep it as ``body`` (the plain-text fallback,
and what agents read back in their history) and add the HTML rendering as
``formatted_body`` with ``format: org.matrix.custom.html``, as Element does for
people's messages.

The HTML is CommonMark with tables and strikethrough. Raw HTML in the text is
escaped, never passed through, and links only keep safe schemes, so model output
can't inject markup. Clients must still sanitize ``formatted_body``, as for any
message.
"""

from __future__ import annotations

import re

from markdown_it import MarkdownIt

HTML_FORMAT = "org.matrix.custom.html"

_markdown = MarkdownIt("commonmark", {"html": False, "breaks": True}).enable(
    ["table", "strikethrough"]
)
_TAG = re.compile(r"</?([a-zA-Z][a-zA-Z0-9]*)")


def markdown_to_html(text: str) -> str:
    """The text rendered as HTML (CommonMark, tables, strikethrough; no raw HTML)."""
    html: str = _markdown.render(text)
    return html.strip()


def markdown_content(text: str) -> dict[str, str]:
    """``format`` and ``formatted_body`` for a message whose body is ``text``, or
    nothing when the text has no formatting (just paragraphs and line breaks)."""
    html = markdown_to_html(text)
    if set(_TAG.findall(html)) <= {"p", "br"}:
        return {}
    return {"format": HTML_FORMAT, "formatted_body": html}
