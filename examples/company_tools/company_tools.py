"""Example agent tools for self-hosted GitLab, Jira and Confluence, acting with the
access of the person who asks.

Each function returns a Pydantic AI ``FunctionToolset`` for one service; give an
agent the ones you need::

    from company_tools import confluence_tools, gitlab_tools, jira_tools

    assistant = MatrixAgent(
        localpart="assistant",
        model="openai:gpt-5-mini",
        toolsets=[gitlab_tools(), jira_tools(), confluence_tools()],
        approval_by="requester",  # only the asker approves what acts as them
    )

The argument is the service's ``id`` in ``FCS_AGENTS__CONNECTIONS`` (the
defaults are ``gitlab``, ``jira`` and ``confluence``). Every tool gets an HTTP
client with the asker's own token from ``ctx.deps.connection(...)``; tools that
change something need the asker's approval.

They use the REST APIs of the self-hosted (Server / Data Center) editions:
GitLab ``/api/v4``, Jira ``/rest/api/2`` and Confluence ``/rest/api``. Copy this
file into your project and change it freely: it's an example, not part of the
package.
"""

from __future__ import annotations

import html
import re
from typing import Any
from urllib.parse import quote

import httpx
from pydantic_ai import FunctionToolset, RunContext

from fast_chat_server.agents import AgentContext, ServiceConnection

Ctx = RunContext[AgentContext[Any]]

# Keep what tools return short: everything goes into the model's context.
MAX_ITEMS = 20
MAX_TEXT = 3000


# --- helpers shared by the tools -----------------------------------------------------------


def problem(conn: ServiceConnection, resp: httpx.Response, what: str) -> str | None:
    """A sentence for the model when the service said no, or None if it worked.

    401 never gets here: the connection raises ``ConnectionNeeded`` and the person
    is asked to connect again. Anything else is told to the model, which tells the
    person, instead of failing the whole answer.
    """
    if resp.is_success:
        return None
    if resp.status_code == 403:
        return f"{conn.name} says you don't have permission to {what}."
    if resp.status_code == 404:
        return f"{conn.name} found nothing to {what} (404): check the name or key."
    detail = resp.text[:300].strip()
    return f"{conn.name} couldn't {what} ({resp.status_code}): {detail}"


def shorten(text: str | None, limit: int = MAX_TEXT) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else text[:limit] + " [...]"


def html_to_text(markup: str) -> str:
    """Confluence's storage format (XHTML) as plain text, roughly."""
    text = re.sub(r"(?is)<(script|style)\b.*?</\1>", "", markup)
    text = re.sub(r"(?i)<br\s*/?>|</(p|div|h[1-6]|li|tr|table|pre)>", "\n", text)
    text = re.sub(r"(?i)<li\b[^>]*>", "- ", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    return re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+", " ", text)).strip()


# --- GitLab ----------------------------------------------------------------------------------


def gitlab_tools(service: str = "gitlab") -> FunctionToolset[AgentContext[Any]]:
    """Merge requests and issues on a self-hosted GitLab (``/api/v4``)."""
    tools: FunctionToolset[AgentContext[Any]] = FunctionToolset()

    def project_path(project: str) -> str:
        # A project is its numeric id or its path ("group/project"), URL-encoded.
        return f"/api/v4/projects/{quote(project, safe='')}"

    @tools.tool
    async def gitlab_my_merge_requests(ctx: Ctx, reviewing: bool = False) -> str:
        """List my open GitLab merge requests.

        Args:
            reviewing: True for the ones I'm asked to review, False for the ones assigned to me.
        """
        gitlab = await ctx.deps.connection(service)
        params: dict[str, Any] = {"state": "opened", "per_page": MAX_ITEMS}
        if reviewing:
            # GitLab filters reviewers by user name: ask who the token belongs to.
            me = await gitlab.get("/api/v4/user")
            if failed := problem(gitlab, me, "look up your user"):
                return failed
            params = {**params, "scope": "all", "reviewer_username": me.json()["username"]}
        else:
            params["scope"] = "assigned_to_me"
        resp = await gitlab.get("/api/v4/merge_requests", params=params)
        if failed := problem(gitlab, resp, "list merge requests"):
            return failed
        mrs = resp.json()
        if not mrs:
            return "No open merge requests."
        return "\n".join(
            f"{mr['references']['full']}: {mr['title']} ({mr['web_url']})" for mr in mrs
        )

    @tools.tool
    async def gitlab_merge_request(ctx: Ctx, project: str, iid: int) -> str:
        """Read a GitLab merge request: title, state, author, description.

        Args:
            project: the project's path, such as "platform/api", or its numeric id.
            iid: the merge request's number in the project (the 12 in !12).
        """
        gitlab = await ctx.deps.connection(service)
        resp = await gitlab.get(f"{project_path(project)}/merge_requests/{iid}")
        if failed := problem(gitlab, resp, f"read merge request !{iid} in {project}"):
            return failed
        mr = resp.json()
        return (
            f"!{iid} {mr['title']} [{mr['state']}] by {mr['author']['name']}, "
            f"{mr['source_branch']} -> {mr['target_branch']}\n{mr['web_url']}\n\n"
            f"{shorten(mr.get('description'))}"
        )

    @tools.tool(requires_approval=True)
    async def gitlab_comment_on_merge_request(ctx: Ctx, project: str, iid: int, text: str) -> str:
        """Comment on a GitLab merge request, as me.

        Args:
            project: the project's path, such as "platform/api", or its numeric id.
            iid: the merge request's number in the project.
            text: the comment (Markdown).
        """
        gitlab = await ctx.deps.connection(service)
        resp = await gitlab.post(
            f"{project_path(project)}/merge_requests/{iid}/notes", json={"body": text}
        )
        if failed := problem(gitlab, resp, f"comment on !{iid} in {project}"):
            return failed
        return f"Commented on {project}!{iid}."

    @tools.tool(requires_approval=True)
    async def gitlab_create_issue(ctx: Ctx, project: str, title: str, description: str = "") -> str:
        """Open a GitLab issue, as me.

        Args:
            project: the project's path, such as "platform/api", or its numeric id.
            title: the issue's title.
            description: the issue's description (Markdown).
        """
        gitlab = await ctx.deps.connection(service)
        resp = await gitlab.post(
            f"{project_path(project)}/issues", json={"title": title, "description": description}
        )
        if failed := problem(gitlab, resp, f"open an issue in {project}"):
            return failed
        issue = resp.json()
        return f"Opened {project}#{issue['iid']}: {issue['web_url']}"

    return tools


# --- Jira ------------------------------------------------------------------------------------


def jira_tools(service: str = "jira") -> FunctionToolset[AgentContext[Any]]:
    """Issues on a self-hosted Jira (``/rest/api/2``)."""
    tools: FunctionToolset[AgentContext[Any]] = FunctionToolset()

    def browse(jira: ServiceConnection, key: str) -> str:
        return f"{jira.base_url}/browse/{key}"

    @tools.tool
    async def jira_search(ctx: Ctx, jql: str) -> str:
        """Find Jira issues with a JQL query.

        Args:
            jql: for example 'assignee = currentUser() AND resolution = Unresolved
                ORDER BY updated DESC' or 'project = OPS AND text ~ "certificate"'.
        """
        jira = await ctx.deps.connection(service)
        resp = await jira.get(
            "/rest/api/2/search",
            params={
                "jql": jql,
                "maxResults": MAX_ITEMS,
                "fields": "summary,status,assignee,priority",
            },
        )
        if failed := problem(jira, resp, "search issues"):
            return failed
        found = resp.json()
        issues = found.get("issues", [])
        if not issues:
            return "No issues found."
        lines = []
        for issue in issues:
            fields = issue["fields"]
            assignee = (fields.get("assignee") or {}).get("displayName", "unassigned")
            status = (fields.get("status") or {}).get("name", "?")
            lines.append(f"{issue['key']}: {fields['summary']} [{status}, {assignee}]")
        more = found.get("total", len(issues)) - len(issues)
        return "\n".join(lines) + (f"\n(and {more} more)" if more > 0 else "")

    @tools.tool
    async def jira_issue(ctx: Ctx, key: str) -> str:
        """Read a Jira issue: summary, status, assignee, description and recent comments.

        Args:
            key: the issue key, such as "OPS-7".
        """
        jira = await ctx.deps.connection(service)
        resp = await jira.get(
            f"/rest/api/2/issue/{quote(key)}",
            params={"fields": "summary,status,assignee,reporter,description,comment"},
        )
        if failed := problem(jira, resp, f"read {key}"):
            return failed
        fields = resp.json()["fields"]
        comments = (fields.get("comment") or {}).get("comments", [])[-5:]
        text = [
            f"{key}: {fields['summary']} [{(fields.get('status') or {}).get('name', '?')}]",
            f"Assignee: {(fields.get('assignee') or {}).get('displayName', 'unassigned')}",
            browse(jira, key),
            "",
            shorten(fields.get("description")),
        ]
        for c in comments:
            text.append(f"\n{c['author']['displayName']}: {shorten(c['body'], 500)}")
        return "\n".join(text)

    @tools.tool(requires_approval=True)
    async def jira_comment(ctx: Ctx, key: str, text: str) -> str:
        """Comment on a Jira issue, as me.

        Args:
            key: the issue key, such as "OPS-7".
            text: the comment (Jira wiki markup).
        """
        jira = await ctx.deps.connection(service)
        resp = await jira.post(f"/rest/api/2/issue/{quote(key)}/comment", json={"body": text})
        if failed := problem(jira, resp, f"comment on {key}"):
            return failed
        return f"Commented on {key}: {browse(jira, key)}"

    @tools.tool(requires_approval=True)
    async def jira_create_issue(
        ctx: Ctx, project: str, summary: str, description: str = "", issue_type: str = "Task"
    ) -> str:
        """Create a Jira issue, as me.

        Args:
            project: the project key, such as "OPS".
            summary: the issue's summary (one line).
            description: the issue's description (Jira wiki markup).
            issue_type: "Task", "Bug", "Story", ... as the project has them.
        """
        jira = await ctx.deps.connection(service)
        resp = await jira.post(
            "/rest/api/2/issue",
            json={
                "fields": {
                    "project": {"key": project},
                    "summary": summary,
                    "description": description,
                    "issuetype": {"name": issue_type},
                }
            },
        )
        if failed := problem(jira, resp, f"create an issue in {project}"):
            return failed
        key = resp.json()["key"]
        return f"Created {key}: {browse(jira, key)}"

    return tools


# --- Confluence ------------------------------------------------------------------------------


def confluence_tools(service: str = "confluence") -> FunctionToolset[AgentContext[Any]]:
    """Pages on a self-hosted Confluence (``/rest/api``)."""
    tools: FunctionToolset[AgentContext[Any]] = FunctionToolset()

    def page_url(wiki: ServiceConnection, page: dict[str, Any]) -> str:
        webui: str = page.get("_links", {}).get("webui", f"/pages/{page['id']}")
        return wiki.base_url + webui

    @tools.tool
    async def confluence_search(ctx: Ctx, text: str, space: str | None = None) -> str:
        """Find Confluence pages that mention some text.

        Args:
            text: words to look for.
            space: a space key, such as "ENG", to search only there.
        """
        wiki = await ctx.deps.connection(service)
        quoted = text.replace("\\", "\\\\").replace('"', '\\"')
        cql = f'type = page AND text ~ "{quoted}"'
        if space:
            cql += f' AND space = "{space}"'
        resp = await wiki.get("/rest/api/content/search", params={"cql": cql, "limit": MAX_ITEMS})
        if failed := problem(wiki, resp, "search pages"):
            return failed
        pages = resp.json().get("results", [])
        if not pages:
            return "No pages found."
        return "\n".join(f"{p['id']}: {p['title']} ({page_url(wiki, p)})" for p in pages)

    @tools.tool
    async def confluence_page(ctx: Ctx, page_id: str) -> str:
        """Read a Confluence page as text.

        Args:
            page_id: the page's id (from a search, or the number in its URL).
        """
        wiki = await ctx.deps.connection(service)
        resp = await wiki.get(
            f"/rest/api/content/{quote(page_id)}", params={"expand": "body.storage,version,space"}
        )
        if failed := problem(wiki, resp, f"read page {page_id}"):
            return failed
        page = resp.json()
        body = html_to_text(page["body"]["storage"]["value"])
        return (
            f"{page['title']} (space {page['space']['key']}, version "
            f"{page['version']['number']})\n{page_url(wiki, page)}\n\n{shorten(body)}"
        )

    @tools.tool(requires_approval=True)
    async def confluence_create_page(
        ctx: Ctx, space: str, title: str, text: str, parent_id: str | None = None
    ) -> str:
        """Create a Confluence page, as me.

        Args:
            space: the space key, such as "ENG".
            title: the page title.
            text: the page's content, as plain text (paragraphs separated by blank lines).
            parent_id: the id of the page to put it under, if any.
        """
        wiki = await ctx.deps.connection(service)
        paragraphs = [p.strip() for p in text.split("\n\n") if p.strip()]
        storage = "".join(f"<p>{html.escape(p).replace(chr(10), '<br/>')}</p>" for p in paragraphs)
        page: dict[str, Any] = {
            "type": "page",
            "title": title,
            "space": {"key": space},
            "body": {"storage": {"value": storage, "representation": "storage"}},
        }
        if parent_id:
            page["ancestors"] = [{"id": parent_id}]
        resp = await wiki.post("/rest/api/content", json=page)
        if failed := problem(wiki, resp, f"create a page in {space}"):
            return failed
        created = resp.json()
        return f"Created page {created['id']}: {page_url(wiki, created)}"

    return tools
