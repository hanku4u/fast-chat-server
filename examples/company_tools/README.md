# Example: an assistant for GitLab, Jira and Confluence

An agent that works with your company's self-hosted GitLab, Jira and Confluence
**as the person who asks**: each person connects their own account once, and the
assistant reads and writes with their access. Changes (comments, new issues,
new pages) wait for that person's approval.

| File | What it is |
|---|---|
| [`company_tools.py`](company_tools.py) | The tools, one Pydantic AI toolset per service. Copy it into your project and change it |
| [`app.py`](app.py) | A chat server with the assistant, using the toolsets of the services you configure |

The [guide to writing tools for company services](../../docs/company-tools.md)
explains the choices made here.

## The tools

| Service | Reads | Changes (need approval) |
|---|---|---|
| GitLab (`/api/v4`) | `gitlab_my_merge_requests` (assigned to me, or to review), `gitlab_merge_request` | `gitlab_comment_on_merge_request`, `gitlab_create_issue` |
| Jira (`/rest/api/2`) | `jira_search` (JQL), `jira_issue` | `jira_comment`, `jira_create_issue` |
| Confluence (`/rest/api`) | `confluence_search`, `confluence_page` | `confluence_create_page` |

They target the self-hosted editions (GitLab, Jira and Confluence Server or Data
Center) with personal access tokens.

## Run it

You need a project set up as in [getting started](../../docs/getting-started.md)
(stages 1 to 5): `uv`, `fast-chat-server` and an `env.sh`. Copy both files into
your project folder, then add to `env.sh`:

```bash
# Encrypts the tokens people save (make it once: openssl rand -base64 32).
export FCS_AGENTS__CREDENTIALS_KEY=...

# Your services. Leave out the ones you don't have; keep these ids, which
# app.py uses to pick each service's tools.
export FCS_AGENTS__CONNECTIONS='[
  {"id": "gitlab", "kind": "gitlab", "base_url": "https://gitlab.corp.example",
   "token_url": "https://gitlab.corp.example/-/user_settings/personal_access_tokens"},
  {"id": "jira", "kind": "jira", "base_url": "https://jira.corp.example",
   "token_url": "https://jira.corp.example/secure/ViewProfile.jspa"},
  {"id": "confluence", "kind": "confluence", "base_url": "https://confluence.corp.example",
   "token_url": "https://confluence.corp.example/plugins/personalaccesstokens/usertokens.action"}
]'

# The assistant's model (any Pydantic AI model name) and its key.
export ASSISTANT_MODEL=openai:gpt-5-mini
export OPENAI_API_KEY=sk-...
```

Then:

```bash
source env.sh
uv run uvicorn app:app --port 8008 --timeout-graceful-shutdown 5
```

Sign in, open *Profile > Connections*, paste a personal access token for each
service you use, and message **Assistant**: "what merge requests am I
reviewing?", "summarize OPS-7", "find the release runbook".

If your services use certificates from an internal certificate authority, add
`"ca_bundle": "/path/to/company-ca.pem"` to each; behind a proxy, list them in
`NO_PROXY`. See [on a corporate network](../../docs/company-tools.md#on-a-corporate-network).

## Tests

[`tests/integration/test_example_company_tools.py`](../../tests/integration/test_example_company_tools.py)
runs these tools through an agent against fake services: the requests they
send, what they return, approvals and errors.
