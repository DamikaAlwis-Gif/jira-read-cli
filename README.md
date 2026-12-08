# jira-read-cli — read-only Jira Cloud CLI

A single-file Python CLI that reads Jira Cloud and prints REST responses as
JSON — built for humans **and** AI agents (ships as an agent skill: `SKILL.md`).

```
atlassian_tool.py <operation> --params-json '<json>'   →   Jira JSON on stdout
```

The interesting part: it has **two auth backends**, chosen automatically —

- **API token** (`JIRA_TOKEN` set): classic Basic auth against `/rest/api/3`.
- **Browser session** (`JIRA_TOKEN` empty): a persistent Chrome profile is
  driven headlessly by Playwright, and the same REST calls go through in-page
  `fetch()` with your login cookie. **This is for orgs where admins block API
  tokens** — if you can log into Jira in a browser, this tool can read it.

## Install

```bash
# As an agent skill (Codex/Devin/Claude shared skills dir):
ln -s "$PWD" ~/.agents/skills/atlassian-tool

# Or just call scripts/atlassian_tool.py directly.
```

## Setup

Create the credential env file (mode `0600`), e.g. `~/.lab-atlassian/jira.env`:

```bash
JIRA_HOST=your-site.atlassian.net
JIRA_EMAIL=                 # API-token backend
JIRA_TOKEN=                 # API-token backend; leave EMPTY for browser backend
JIRA_BROWSER_PROFILE=~/.lab-atlassian/browser-profile
```

**Browser backend only** — do the one-time login:

```bash
set -a; source ~/.lab-atlassian/jira.env; set +a
uv run --with 'httpx>=0.27.0' python3 scripts/atlassian_tool.py \
    jira_login --params-json '{}'
```

A Chrome window opens; log into Jira normally (SSO/2FA/captcha included). The
script detects the session, prints your account, and closes itself. After
that, every read runs headlessly until the session expires (re-run
`jira_login` when calls start returning `401`).

## Usage

```bash
set -a; source ~/.lab-atlassian/jira.env; set +a
uv run --with 'httpx>=0.27.0' python3 scripts/atlassian_tool.py <op> --params-json '<json>'
```

| Operation | Params | What it calls |
|---|---|---|
| `jira_myself` | `{}` | `GET /rest/api/3/myself` |
| `jira_get_issue` | `issue_key`, `fields`?, `expand`? | `GET /rest/api/3/issue/{key}` |
| `jira_get_comments` | `issue_key`, `limit`?, `start_at`? | `GET /rest/api/3/issue/{key}/comment` |
| `jira_search` | `jql`, `fields`?, `limit`?, `next_page_token`? | `GET /rest/api/3/search/jql` |
| `jira_get_attachment` | `attachment_id`, `output` | `GET /rest/api/3/attachment/content/{id}` → file |
| `jira_login` | `timeout_seconds`? | browser backend: interactive login |

```bash
# Examples
... jira_get_issue --params-json '{"issue_key": "ABC-123", "fields": "summary,status,description,attachment"}'
... jira_search --params-json '{"jql": "assignee = currentUser() AND statusCategory != Done", "fields": "summary,status"}'
... jira_get_attachment --params-json '{"attachment_id": "12345", "output": "/tmp/shot.png"}'
```

## Requirements

- `uv` on PATH (injects `httpx`, and `playwright` when the browser backend is
  used — the tool re-execs itself under `uv run --with playwright` if needed).
- For the browser backend: Chrome or Chromium, and one manual `jira_login`.

## Behaviour notes

- **Read-only by design.** No write, transition, comment, or upload ops exist.
- Errors exit non-zero with `op: <status> — <body>` on stderr; transient
  failures (`429`, `5xx`, transport) retry up to 3× honouring `Retry-After`.
- `description` fields return **ADF** (Atlassian Document Format) JSON — add
  `"expand": "renderedFields"` for rendered HTML.
- `ATLASSIAN_HEADFUL=1` forces a visible browser window (helps past bot checks).
- Credentials never echo: the token and the profile are both treated as
  secrets — keep the env file `0600` and the profile dir `0700`, outside repos.

## License

MIT — see [LICENSE](LICENSE).
