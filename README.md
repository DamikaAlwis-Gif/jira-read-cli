# jira-read-cli

**Read Jira Cloud tickets from the command line — even when your organization
blocks API tokens.**

One small Python script. You give it a ticket key or a JQL search, it prints
the JSON back. No frameworks, no build, no service to run.

```bash
atlassian_tool.py jira_get_issue --params-json '{"issue_key": "PROJ-123"}'
```

## What can it do?

| Operation | What you get |
|---|---|
| `jira_get_issue` | A ticket: summary, status, description, attachment list, any fields you ask for |
| `jira_get_comments` | The comment thread on a ticket |
| `jira_search` | JQL search results — anything Jira's own search bar can find |
| `jira_get_attachment` | Downloads a file/image attached to a ticket |
| `jira_myself` | A connectivity check — tells you which account you're logged in as |
| `jira_login` | Opens a browser window so you can log in once (see below) |

Everything is **read-only** — there is no operation that writes, comments,
transitions, or uploads, and that's deliberate.

## How can it work without an API token?

Two ways, picked automatically:

- **You have a token** → it calls Jira's REST API directly (classic email + token auth).
- **You don't** (tokens blocked by your org) → it launches an **invisible
  Chrome** holding your normal login, and asks the page to fetch the same
  REST endpoints — the same way Jira's own web app does. If you can open Jira
  in a browser, this works.

You log in **once** in a real browser window; afterwards everything runs
headlessly until the session expires (days–weeks), then you log in once more.

## Setup — 3 steps

**1. Get the files**

```bash
git clone https://github.com/DamikaAlwis-Gif/jira-read-cli.git
cd jira-read-cli
```

**2. Create the credentials file** — `~/.lab-atlassian/jira.env` (must be
mode `0600`):

```bash
JIRA_HOST=your-site.atlassian.net
JIRA_EMAIL=
JIRA_TOKEN=
JIRA_BROWSER_PROFILE=~/.lab-atlassian/browser-profile
```

Leave `JIRA_EMAIL` / `JIRA_TOKEN` empty to use the browser backend. Fill them
in if you have an API token — the tool then skips the browser entirely.

**3. Log in once** (browser backend only):

```bash
set -a; source ~/.lab-atlassian/jira.env; set +a
uv run --with 'httpx>=0.27.0' python3 scripts/atlassian_tool.py \
    jira_login --params-json '{}'
```

A Chrome window opens → log into Jira as usual → the window closes by itself
and prints your account. Done.

**Requirements:** [uv](https://docs.astral.sh/uv/) on PATH, and Chrome (or
Chromium) for the browser backend. Everything else installs itself on first
run.

## Everyday usage

The pattern never changes — source the env file, run one command:

```bash
set -a; source ~/.lab-atlassian/jira.env; set +a
uv run --with 'httpx>=0.27.0' python3 scripts/atlassian_tool.py <op> --params-json '<json>'
```

```bash
# Who am I logged in as?
... jira_myself --params-json '{}'

# Read a ticket
... jira_get_issue --params-json '{"issue_key": "PROJ-123", "fields": "summary,status,description,attachment"}'

# Read the comments
... jira_get_comments --params-json '{"issue_key": "PROJ-123"}'

# Search — same JQL as Jira's advanced search
... jira_search --params-json '{"jql": "assignee = currentUser() AND statusCategory != Done", "fields": "summary,status"}'
# more than 50 results? pass  "next_page_token": "<token from the response>"

# Download an attachment (get ids from the issue's "attachment" field)
... jira_get_attachment --params-json '{"attachment_id": "12345", "output": "/tmp/shot.png"}'
```

Output is Jira's own REST JSON — pipe it to `jq` or parse it however you like.

Tips:

- Ticket descriptions come back as **ADF** (Jira's structured JSON). Want
  readable HTML instead? Add `"expand": "renderedFields"`.
- `ATLASSIAN_HEADFUL=1` makes the browser visible — handy if a run ever hits
  a bot check and you want to see it.

## When things go wrong

| Message | What it means | Fix |
|---|---|---|
| `Missing JIRA_HOST` | env file wasn't sourced | re-run the `set -a; source …` line |
| `session is not authenticated` | your login expired | run `jira_login` once |
| `… not authenticated (200)` | session expired, redirected to login | `jira_login` |
| `429 …` or `5xx` | Jira is throttling/down | wait; it already auto-retries 3× |
| `browser fetch failed` | Chrome wouldn't launch | `ATLASSIAN_HEADFUL=1` to watch what happens |

## Using it with AI agents

The repo doubles as an agent skill (`SKILL.md`). Symlink it into a skills
directory and any agent that scans it can call the CLI:

```bash
ln -s "$PWD" ~/.agents/skills/atlassian-tool    # or ~/.claude/skills/
```

## Security notes

- The tool **never prints** tokens or cookies — credentials live only in the
  env file (`0600`) and the Chrome profile (`0700`), both outside this repo.
- The browser profile is a real credential: anyone who copies that folder can
  reuse your Jira session. Don't commit it, don't share it.

## License

MIT — see [LICENSE](LICENSE).
