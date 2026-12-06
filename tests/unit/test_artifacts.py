from __future__ import annotations

from typing import Any

import pytest

from fast_chat_server.agents.artifacts import artifact_content, artifact_filename, parse_artifact


def message(**changes: Any) -> dict[str, Any]:
    content = artifact_content(
        "mxc://example.org/abc", 12, artifact_id="a1", kind="csv", title="Costs", version=2
    )
    meta = {**content["fcs.artifact"], **changes.pop("meta", {})}
    return {
        "type": "m.room.message",
        "event_id": "$e",
        "sender": "@bob:example.org",
        "origin_server_ts": 5,
        "content": {**content, "fcs.artifact": meta, **changes},
    }


def test_the_content_of_a_version() -> None:
    content = message()["content"]
    assert content == {
        "msgtype": "m.file",
        "body": "Costs (version 2)",
        "filename": "costs.csv",
        "url": "mxc://example.org/abc",
        "info": {"mimetype": "text/csv; charset=utf-8", "size": 12},
        "fcs.artifact": {"id": "a1", "kind": "csv", "title": "Costs", "version": 2},
    }
    artifact = parse_artifact(message())
    assert artifact is not None
    assert (artifact.id, artifact.kind, artifact.version, artifact.size) == ("a1", "csv", 2, 12)
    assert artifact.describe() == 'document "Costs" (csv, id a1, version 2)'


@pytest.mark.parametrize(
    "changes",
    [
        {"msgtype": "m.text"},
        {"url": "https://example.org/costs.csv"},
        {"fcs.artifact": "a1"},
        {"meta": {"id": "../etc"}},
        {"meta": {"kind": "html"}},
        {"meta": {"title": " "}},
        {"meta": {"version": 0}},
        {"meta": {"version": "2"}},
        {"meta": {"version": True}},
    ],
)
def test_malformed_artifacts_are_ignored(changes: dict[str, Any]) -> None:
    assert parse_artifact(message(**changes)) is None


def test_file_names_come_from_titles() -> None:
    assert artifact_filename("Q3 plan: draft #2", "markdown") == "q3-plan-draft-2.md"
    assert artifact_filename("日本", "text") == "document.txt"
