# Getting started, step by step

This guide takes you from an empty computer to a working team chat with AI
agents, one small step at a time. It is written for engineers who are
comfortable with technical work but don't write software every day: every
command is given in full, and each step says what it does and how to check that
it worked.

You will build it up in stages. Each stage works on its own, so you can stop at
any point:

| Stage | You get | Needs |
|---|---|---|
| [1. Prepare your computer](#1-prepare-your-computer) | The tools | About 5 minutes |
| [2. Create the project](#2-create-the-project) | A folder with the chat server installed | Internet access |
| [3. Start a chat server](#3-start-a-chat-server) | Chat in your browser, with user names and passwords | |
| [4. Invite your team](#4-invite-your-team) | Other people on your network can join | |
| [5. Your first agent](#5-your-first-agent) | An AI assistant in the chat, on your account | An OpenAI key, or an Ollama server |
| [6. Agents on everyone's own AI account](#6-agents-on-everyones-own-ai-account) | Each person pays for (or hosts) their own AI | |
| [7. Agents that use your company's tools](#7-agents-that-use-your-companys-tools) | An agent that works in GitLab, Jira and Confluence with each person's own access | Those services, self-hosted or cloud |
| [8. Keep it safe](#8-keep-it-safe) | Backups, and what never to lose | |

[Troubleshooting](#troubleshooting) at the end covers the problems people hit
most.

## Words used in this guide

- **Terminal:** the window where you type commands. On macOS it's the
  *Terminal* app; on Linux, any terminal; on Windows, use
  [WSL](https://learn.microsoft.com/windows/wsl/install) (Ubuntu) and run
  everything inside it.
- **Command:** a line you type in the terminal and run with Enter. In this
  guide commands are in grey boxes. Type or paste them exactly; a line that
  starts with `#` is a note for you, and the terminal ignores it.
- **Project folder:** one folder that holds everything for your chat server:
  its settings, its data and its Python packages.
- **Package:** a piece of software installed with a package manager. Here, the
  chat server is the package `fast-chat-server`.
- **Environment variable:** a named setting the terminal passes to programs,
  such as `FCS_SERVER_NAME=localhost`. The chat server reads all its settings
  from environment variables whose names start with `FCS_`.
- **`localhost`:** "this computer". `http://localhost:8008` is a web page served
  by a program on your own computer, on **port** 8008 (a port is a numbered
  door; each server program listens on its own).
- **Agent:** an AI assistant that appears in the chat as a user. You talk to it
  the same way you talk to a person.
- **LLM provider:** the service that runs the AI model, such as OpenAI, or a
  model server you run yourself, such as [Ollama](https://ollama.com).
- **Personal access token:** a long password-like code a service (GitLab, Jira,
  Confluence) gives you from your profile there, so programs can act as you.
  Treat it like a password.

## 1. Prepare your computer

You need one tool, **uv**. It installs Python and the chat server for you, and
keeps them inside your project folder so nothing else on your computer changes.

Open a terminal and run:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Close the terminal and open a new one (so it finds the new tool), then check:

```bash
uv --version
```

You should see `uv` and a version number. If you see `command not found`, see
[Troubleshooting](#troubleshooting).

## 2. Create the project

Make the project folder and go into it. This guide calls it `team-chat`; any
name works.

```bash
uv init --bare --python 3.13 team-chat
cd team-chat
```

`uv init` made the folder with one file, `pyproject.toml`, which lists what the
project needs. uv keeps it up to date; you won't edit it by hand.

Install the chat server:

```bash
uv add 'fast-chat-server[server,agents]'
```

The part in square brackets picks optional parts: `server` runs it, `agents`
adds AI agents. This downloads Python 3.13 if needed, makes a private Python
installation in the folder `.venv`, and installs the chat server into it. Check:

```bash
uv run fcs --help
```

You should see a list of commands (`run`, `user`, `migrate` and others).
`uv run` runs a program from your project's private installation; you'll put
it in front of every `fcs` command.

> **Installing a version that isn't released yet:** see
> [Appendix: install from GitHub](#appendix-install-from-github).

**From now on, every command runs inside the `team-chat` folder.** When you open
a new terminal, go back there first with `cd team-chat` (or the full path).

## 3. Start a chat server

### The settings file

The server reads its settings from environment variables. Rather than typing
them every time, keep them in a file and load it before each start.

Create a file called `env.sh` in the project folder with any text editor, with
this content:

```bash
# Settings for the chat server. Load them with:  source env.sh

# The server's name. It becomes part of every user ID: @alice:localhost.
# Choose it once: changing it later makes it a different server.
export FCS_SERVER_NAME=localhost

# Sign in with a user name and password.
export FCS_AUTH__PASSWORD_LOGIN=true

# The server's identity key. Created on the first start; keep it safe (stage 8).
export FCS_SIGNING_KEY_PATH=./signing.key
```

(Two underscores, as in `FCS_AUTH__PASSWORD_LOGIN`, mean "a setting inside a
group": `password_login` in the `auth` group. Every setting is listed in
[configuration.md](configuration.md).)

Load it:

```bash
source env.sh
```

Nothing is printed: that's normal. **Settings last only as long as the terminal
window.** In every new terminal, run `source env.sh` again before starting the
server or running `fcs` commands; forgetting is the most common cause of
problems.

### Create the first user

Create yourself an account with admin rights:

```bash
uv run fcs user add admin --admin
```

It asks for a password twice (at least 8 characters; nothing appears while you
type). You'll see `created @admin:localhost (server admin)`. This also created
the database, `fcs.db`, in the project folder.

### Start it

```bash
uv run fcs run
```

The server is running when you see `Uvicorn running on http://127.0.0.1:8008`.
It keeps running while the terminal is open; the terminal won't take new
commands meanwhile. **To stop it, press Ctrl+C.** To start it again, run the same
command (after `source env.sh`, if it's a new terminal).

Open **http://localhost:8008** in your browser and sign in as `admin` with your
password. You're in the web client: rooms on the left, the conversation in the
middle.

### Try it alone

1. Click **＋** next to *Rooms* to create a room, and send a message.
2. Hover over a message for reactions and threads; paste an image into the
   message box.
3. Click **🛡 Server admin** in the sidebar: the admin console, where you manage
   users and rooms.

### A second user, to chat with

1. In **Server admin > Users**, click **＋ Create user**, and create `bob` with a
   password.
2. Open a private (incognito) browser window, go to http://localhost:8008 and
   sign in as bob. (A private window keeps its own sign-in, so you can be admin
   and bob side by side.)
3. As admin, open your room, click its **⋯** menu (in the sidebar) and choose
   **Invite people**, then invite bob. Bob accepts, and you can chat.

Users can also be created in the terminal, which is handy for many at once:
`uv run fcs user add bob`. `uv run fcs user passwd bob` resets a password.

## 4. Invite your team

So far, only your own computer can reach the server. To let colleagues on the
same network join, start it so it listens on the network, not only on
`localhost`:

```bash
uv run fcs run --host 0.0.0.0
```

Find your computer's address on the network (on Linux, `hostname -I`; on macOS,
*System Settings > Wi-Fi > Details*), for example `192.168.4.20`. Colleagues
open `http://192.168.4.20:8008`. You may need to allow port 8008 in your
computer's firewall.

Create an account for each person in the admin console and send them their
password, or let people sign up themselves by adding this to `env.sh` (then
`source env.sh` and restart):

```bash
export FCS_AUTH__REGISTRATION=open
```

The login page then has **Create an account**.

> **Only on a network you trust.** The connection is plain `http`, so passwords
> travel unencrypted, and with open sign-up anyone who can reach the server can
> make an account. For a real deployment, put it behind HTTPS and use company
> sign-in (GitLab SSO): see [Where to go next](#where-to-go-next).

## 5. Your first agent

`fcs run` serves the chat server exactly as installed. To add agents, you
describe them in a small Python file of your own, and start that file instead.
You don't need to know Python: copy the file, then change the text in quotes.

### The app file

Create `app.py` in the project folder:

```python
"""My chat server, with its agents."""

from fast_chat_server import MatrixServer, Settings
from fast_chat_server.agents import MatrixAgent

# The chat server, with the settings from env.sh.
matrix = MatrixServer(Settings())

# An AI assistant. It appears in the chat as @helper:localhost.
helper = MatrixAgent(
    localpart="helper",
    display_name="Helper",
    model="openai:gpt-5-mini",
    instructions="You are a helpful assistant in a team chat. Keep answers short.",
)
matrix.agents.register(helper)

# What the web server runs. Leave this line last.
app = matrix.asgi_app
```

What each part means:

- `localpart` is the agent's user name; with `display_name`, it's how the agent
  appears in the chat.
- `model` says which AI model the agent uses, as `provider:model-name`.
- `instructions` tell the model how to behave. Write them in plain language.
- `matrix.agents.register(helper)` adds the agent to the server. Every agent
  needs this line.

### Give it an AI model

Pick **one** of these and add its lines to `env.sh`.

**OpenAI** (you pay OpenAI for what the agent uses). Get a key at
https://platform.openai.com/api-keys, then:

```bash
export OPENAI_API_KEY=sk-...your key...
```

Keep `model="openai:gpt-5-mini"`, or use any other model name your OpenAI
account can use.

**Ollama** (a model server you run yourself, free to use). Install it from
https://ollama.com on this computer or another one, download a model with
`ollama pull gemma3:4b` on that machine, then:

```bash
# Ollama on this computer:
export OLLAMA_BASE_URL=http://localhost:11434/v1
# or, Ollama on another machine (use its address):
# export OLLAMA_BASE_URL=http://192.168.4.210:11434/v1
```

and in `app.py` change the model line to:

```python
    model="ollama:gemma3:4b",
```

The part after `ollama:` must be a model name exactly as Ollama lists it: run
`ollama list` on the Ollama machine, or open `<your Ollama URL>/models` in a
browser (for example http://localhost:11434/v1/models). Pick a chat model:
names with `embed` in them can't chat, and names ending in `cloud` run on
Ollama's online service and only work when that Ollama is signed in to it.

> **Ollama on another machine** only accepts connections from itself by
> default. On that machine, set `OLLAMA_HOST=0.0.0.0` for the Ollama service and
> restart it ([Ollama's FAQ](https://docs.ollama.com/faq) shows how for each
> system). Check from your computer by opening its `/v1/models` page in a
> browser.

### Start it with your app file

Stop the server if it's running (Ctrl+C), then:

```bash
source env.sh
uv run uvicorn app:app --port 8008 --timeout-graceful-shutdown 5
```

`app:app` means "the `app` in `app.py`". (`--timeout-graceful-shutdown 5` makes
sure Ctrl+C never waits more than 5 seconds for unfinished work, such as an agent
still answering; add `--host 0.0.0.0` for your team, as in stage 4.) **From now on, start the server this way**, not with `fcs run`.

Reload http://localhost:8008. **Helper** appears in the sidebar under
*Agents*. Click it and ask a question: it answers in a few seconds, and its
messages carry an *agent* badge.

In a room with other people, agents don't read along. Invite Helper to the room
(**⋯ > Invite people**, then pick it under *Agents*), and mention it by name
(type `@Hel` and pick it) to get an answer; it replies in a thread.

### Give it a skill (optional)

Agents can do things, not only talk: each **tool** is a Python function the
model may decide to call. Add this to `app.py`, after the `helper = ...` block
and before `matrix.agents.register(helper)`:

```python
from pydantic_ai import RunContext
from fast_chat_server.agents import AgentContext


@helper.tool
async def who_is_here(ctx: RunContext[AgentContext[None]]) -> str:
    """List the people in this room."""
    return ", ".join(await ctx.deps.room.members())


@helper.tool(requires_approval=True)
async def announce(ctx: RunContext[AgentContext[None]], text: str) -> str:
    """Post an announcement in the room."""
    await ctx.deps.room.send_notice(f"📢 {text}")
    return "announced"
```

The text in triple quotes tells the model what the tool is for. Restart the
server, then ask Helper "who is here?" and "announce that lunch is at noon".
The second tool has `requires_approval=True`: before it runs, a card appears in
the chat with **Approve** and **Deny**, so a person stays in control. Use that
for anything that changes something.

[agents.md](agents.md) covers what else agents can do: commands, triggers,
history, rate limits and testing.

## 6. Agents on everyone's own AI account

> **Needs a release after 0.1.1.** Until it's out, install from GitHub (see the
> [appendix](#appendix-install-from-github)). `uv pip show fast-chat-server`
> shows the version you have.

With stage 5, every question anyone asks Helper is paid for by your key (or runs
on your Ollama). You can instead have agents use **each person's own** AI
provider: they set it up once in their profile (their OpenAI key, or a model
server such as Ollama), and agents answer them with it. People who haven't set
one up can't use those agents; the chat tells them how to fix that.

### Turn it on

Agents on people's own providers need a **credentials key**: the server uses it
to encrypt the API keys people save. Make one:

```bash
openssl rand -base64 32
```

It prints a line of random characters. Copy it into `env.sh`, along with the
model servers people may use:

```bash
# Encrypts the API keys people save. Make it once and never change or lose it:
# with a different key, every saved key stops working (stage 8).
export FCS_AGENTS__CREDENTIALS_KEY=paste-the-line-here

# Self-hosted model servers people may choose from, exactly as their clients
# reach them, ending in /v1. Several are separated by commas:
# '["http://192.168.4.210:11434/v1", "http://localhost:11434/v1"]'
export FCS_AGENTS__ALLOWED_BASE_URLS='["http://192.168.4.210:11434/v1"]'
```

Paste the generated characters themselves, not the `openssl` command: a
command there would make a new key on every `source env.sh`.

OpenAI is always offered. Leave out `FCS_AGENTS__ALLOWED_BASE_URLS` if people
should only use OpenAI. The list is the only way to offer servers on your own
network, such as an Ollama VM: people can't type in an address of their own
choosing (except public `https` addresses, and only if you allow that with
`FCS_AGENTS__ALLOW_PUBLIC_BASE_URLS=true`). That stops anyone using the chat
server to reach machines on your network.

### An agent that uses the asker's provider

Add a second agent to `app.py`, before the last line:

```python
writer = MatrixAgent(
    localpart="writer",
    display_name="Writer",
    instructions="You help people write: drafts, rewrites and summaries. Be brief.",
    credentials="user",
)
matrix.agents.register(writer)
```

`credentials="user"` makes Writer run on the provider and model of whoever is
asking. It has no `model` line: the person asking picks the model.

Restart the server (`source env.sh` first, since `env.sh` changed).

### Set up your provider, as a user

1. Sign in as bob and click **Writer** under *Agents*. Instead of a message box,
   you see *"Writer runs on your own AI provider… Set one up to chat with it."*
2. Click **Set up AI provider**. Your profile opens at the *AI provider*
   section.
3. Choose the provider:
   - **OpenAI:** paste your key.
   - **Self-hosted (OpenAI-compatible):** pick the server from the list and
     leave the key empty (Ollama needs none).
4. Click **Check and list models**. This checks the connection and fills the
   *Model* list. Pick a chat model.
5. Click **Save AI provider**.

Message Writer: it answers with your model, and its messages show the model's
name. The *AI provider* section then shows what agents used on your account in
the last 30 days. The key is stored encrypted, and never shown again, even to
admins.

Helper keeps running on the server's model (stage 5): each agent uses the
server's model unless it says `credentials="user"`.

**In group rooms**, if someone without a provider mentions Writer, it answers
with a short notice and a **Set up AI provider** button, at most once an hour
per person.

**Admins** see each user's provider (never their key) in **Server admin >
Users**, and can remove it with **Remove key**.

### Every agent on people's own providers

To make that the rule for all agents, add this to `env.sh`:

```bash
export FCS_AGENTS__CREDENTIALS=user
```

Then an agent runs on the server's model only if it says so with
`credentials="server"`, and needs a `model` line for that.

## 7. Agents that use your company's tools

> **Needs a release after 0.1.1.** Until it's out, install from GitHub (see the
> [appendix](#appendix-install-from-github)).

Agents get much more useful when they can look things up where your team
works: "what merge requests am I reviewing?", "summarize OPS-7", "find the
release runbook". In this stage you add an assistant that works in GitLab, Jira
and Confluence **as the person who asks**:

- Each person connects their own account once, by pasting a personal access
  token in their profile. The server stores it encrypted and never shows it
  again, even to admins.
- The assistant can then see and do exactly what that person can, and nothing
  more.
- Before it changes anything (a comment, a new issue, a new page), it shows what
  it will write and waits for that person to approve.

You need the addresses of your GitLab, Jira and Confluence (any of them; leave
out the ones you don't have), and an account on each to try it with.

### Turn it on

Connections use the same **credentials key** as stage 6, to encrypt the tokens
people save. If you skipped stage 6, make one now with `openssl rand -base64 32`
and add it to `env.sh` as `FCS_AGENTS__CREDENTIALS_KEY` (stage 6 shows how).

Then list your services in `env.sh`, with your own addresses:

```bash
# Company services people can connect. Leave out the ones you don't have.
export FCS_AGENTS__CONNECTIONS='[
  {"id": "gitlab", "kind": "gitlab", "base_url": "https://gitlab.corp.example"},
  {"id": "jira", "kind": "jira", "base_url": "https://jira.corp.example"},
  {"id": "confluence", "kind": "confluence", "base_url": "https://confluence.corp.example"}
]'
```

- `base_url` is the address you open in a browser, without anything after the
  host name (unless the service lives under a path, such as
  `https://wiki.corp.example/confluence`).
- Keep the `id`s as they are: the tools below look for these names.
- Mind the punctuation: the whole list is between `'[` and `]'`, entries are
  separated by commas, and the last one has no comma after it.

If your company uses its own certificates for internal sites, add
`"ca_bundle": "/path/to/company-ca.pem"` to each entry, with the certificate
file your IT department provides; see the
[troubleshooting](#troubleshooting) table if connecting fails.

### Add the tools and the assistant

The tools are in an example file you copy into your project folder:

```bash
curl -O https://raw.githubusercontent.com/hanku4u/fast-chat-server/main/examples/company_tools/company_tools.py
```

Add the assistant to `app.py`, before the last line. Keep the services you
listed above, and remove the others from the `toolsets` line:

```python
from company_tools import confluence_tools, gitlab_tools, jira_tools

assistant = MatrixAgent(
    localpart="assistant",
    display_name="Assistant",
    model="openai:gpt-5-mini",
    instructions=(
        "You help people with GitLab, Jira and Confluence. Your tools act as the "
        "person who asks. Look things up before answering, keep answers short and "
        "include links. Before changing anything, say exactly what you will write."
    ),
    toolsets=[gitlab_tools(), jira_tools(), confluence_tools()],
    approval_by="requester",
)
matrix.agents.register(assistant)
```

- `toolsets` gives the assistant the tools for each service.
- `approval_by="requester"` means only the person who asked can approve a
  change, since it's made with their account.
- Use the `model` line from stage 5 (or `credentials="user"` instead, as in
  stage 6). Pick a capable model: small local models often call tools badly.

Restart the server (`source env.sh` first).

### Connect your accounts, as a user

1. Create a personal access token on each service, in your profile there:
   - **GitLab:** your avatar *> Edit profile > Access tokens* (*Preferences >
     Access Tokens* on older versions). Choose the `read_api` scope to
     let the assistant only read, or `api` to let it comment and open issues.
   - **Jira:** your profile picture *> Profile > Personal Access Tokens*.
   - **Confluence:** your profile picture *> Settings > Personal Access Tokens*.

   Copy the token when it's shown: the service shows it only once.
2. In the chat, open your profile (click your name at the bottom left), and find
   **Connections**.
3. Paste the token for each service and click **Connect**. The server checks it
   with the service and shows *Connected as* your name there.

Now message **Assistant**: "what merge requests are assigned to me?",
"summarize OPS-7", "find our release runbook in Confluence". When it wants to
change something, such as commenting on an issue, it shows exactly what it will
send, and **Approve** and **Deny** buttons. Only you can approve it.

If you ask about a service you haven't connected, the assistant answers with a
**Connect** button instead. When a token expires, it asks you to connect again.

Anything the assistant finds is posted in the chat, so everyone in the room
sees it. Ask about private things in your direct chat with it.

**Admins** see who connected which service (never the tokens) in **Server admin
> Users**, and can remove a connection.

### Your own tools

`company_tools.py` is an example to change freely: add the tools your team
needs, remove the ones it doesn't. [Writing tools for company
services](company-tools.md) explains how, for whoever writes them.

## 8. Keep it safe

Everything the server knows is in the project folder:

| File | What it is | If you lose it |
|---|---|---|
| `fcs.db` | The database: users, rooms, messages | Everything is gone |
| `media_store/` | Uploaded images and files | Pictures and files show as missing |
| `signing.key` | The server's identity | Servers you federate with stop trusting it ([federation.md](federation.md)) |
| `env.sh` | Your settings, **including secrets** | You must recreate them; the credentials key can't be recreated |

- **Back up** the whole project folder regularly, with the server stopped
  (Ctrl+C) so the database is consistent.
- **The credentials key** in `env.sh` can't be recovered from anywhere: with a
  new one, everyone has to enter their API key and connect their services
  again.
- **`env.sh` holds secrets** (API keys, the credentials key). Don't email it,
  paste it in chat or put it in a shared folder. If you use git, add `env.sh`,
  `signing.key`, `fcs.db` and `media_store/` to `.gitignore`.
- **Updating** the chat server: stop it, back up, run `uv lock --upgrade-package
  fast-chat-server && uv sync`, then start it. The database is updated
  automatically on start.

## Troubleshooting

| What you see | Why, and the fix |
|---|---|
| `command not found: uv` | The terminal was opened before uv was installed. Open a new terminal. |
| `command not found: fcs` or `uvicorn` | Put `uv run` in front, and run it inside the project folder. |
| An error that mentions `server_name` | The settings aren't loaded: `source env.sh`, in the project folder. |
| `address already in use` | The server is already running in another terminal (stop it there with Ctrl+C), or another program uses port 8008: add `--port 8010` and open http://localhost:8010. |
| Sign-in says the user doesn't exist, but you created it | The server and the `fcs user add` command used different settings or folders. Run both in the project folder, after `source env.sh`. |
| An agent doesn't appear under *Agents* | Check `matrix.agents.register(...)` is in `app.py` for it, that you started with `uvicorn app:app` (not `fcs run`), and restarted after the change. |
| An agent doesn't answer | Look at the terminal running the server: the error is printed there. Usually a missing or wrong `OPENAI_API_KEY`, or an `OLLAMA_BASE_URL` the server can't reach. |
| An agent doesn't answer in a room | In rooms, agents only answer when mentioned (type `@` and pick it from the list), and must be invited first. |
| No *AI provider* section in the profile | `FCS_AGENTS__CREDENTIALS_KEY` isn't set, or no agent has `credentials="user"`. |
| **Check and list models** fails, or the server you want isn't in the list | The server list comes only from `FCS_AGENTS__ALLOWED_BASE_URLS`. Add the address exactly as `http://ADDRESS:11434/v1`, `source env.sh`, restart, reload the page. Check you can open `ADDRESS:11434/v1/models` from the chat server's machine. |
| *"Your saved settings can't be used any more"* | The credentials key changed, or the server was removed from the allowed list. Enter the key again and save. |
| The model answers with an error, or nothing | It may be an embedding model (`embed` in the name), or a `cloud` model on an Ollama that isn't signed in. Pick another model. |
| Ctrl+C takes a long time to stop the server | Add `--timeout-graceful-shutdown 5` to the `uvicorn` command. |
| No *Connections* section in the profile | `FCS_AGENTS__CREDENTIALS_KEY` or `FCS_AGENTS__CONNECTIONS` isn't set: check `env.sh`, `source env.sh`, restart. An error when starting usually means a typo in the `FCS_AGENTS__CONNECTIONS` list. |
| **Connect** says the service *refused the token* | The token was mistyped, has expired, or is for another service. Create a new one and paste it again. |
| **Connect** says *Couldn't reach* the service | The chat server's machine can't open the service's address. Try `curl https://jira.corp.example` there. If it mentions `CERTIFICATE_VERIFY_FAILED`, add `ca_bundle` (stage 7); if the server uses a proxy, add the service's host to `NO_PROXY` in `env.sh`. |
| The assistant says you don't have permission | Your account on that service can't do it (or a GitLab token with only `read_api` was asked to write). |

## Where to go next

| To | Read |
|---|---|
| Company sign-in with GitLab, instead of passwords | [authentication.md](authentication.md), [README: Login with GitLab](../README.md#login-with-gitlab) |
| A real deployment: Postgres, Redis, Docker, HTTPS | [configuration.md](configuration.md) |
| Connect with other departments' chat servers (federation) | [federation.md](federation.md) |
| Store files in S3 or Ceph | [media.md](media.md) |
| More about agents | [agents.md](agents.md) |
| Write tools for your company's services | [company-tools.md](company-tools.md) |
| The admin console and API | [admin.md](admin.md) |
| Monitoring | [observability.md](observability.md) |

## Appendix: install from GitHub

To try changes that aren't released yet, install from GitHub instead of the
`uv add` in [stage 2](#2-create-the-project):

```bash
uv add 'fast-chat-server[server,agents] @ git+https://github.com/hanku4u/fast-chat-server'
```

This doesn't include the web client (released packages come with it built).
Build it once into your installation; this also needs `git` and
[Node.js 22](https://nodejs.org):

```bash
git clone --depth 1 https://github.com/hanku4u/fast-chat-server.git ~/fast-chat-server-src
WEB="$(uv run python -c 'import fast_chat_server, pathlib; print(pathlib.Path(fast_chat_server.__file__).parent / "web")')"
(cd ~/fast-chat-server-src/examples/vue-client && npm ci && npx vite build --outDir "$WEB" --emptyOutDir)
```

The rest of the guide is the same. When you update (`uv lock --upgrade-package
fast-chat-server && uv sync`), run `git pull` in `~/fast-chat-server-src` and
the last two commands again.
