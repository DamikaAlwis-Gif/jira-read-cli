---
name: atlassian-tool
description: Read-only Jira Cloud access — get issues (summary, description/ADF, rendered fields, comments, attachment metadata), search JQL, and download attachment binaries to a file. Two auth backends — API token (Basic auth) or a persistent browser session for orgs that block tokens. The LAB team tooling wires it via LAB_ATLASSIAN_TOOL and LAB_ATLASSIAN_ENV_FILE.
---

# Atlassian tool — read-only Jira Cloud CLI

`scripts/atlassian_tool.py` is a single-file Jira read path: JSON params in,
Jira REST JSON out on stdout. Any agent or script that can run
`<tool> <operation> --params-json '<json>'` can use it — e.g. a ticket-resolver
script wiring it via `LAB_ATLASSIAN_TOOL` / `LAB_ATLASSIAN_ENV_FILE`.

## Auth backends (chosen automatically)

**API token (preferred)** — when `JIRA_TOKEN` is set in the sourced env file,
the tool calls `/rest/api/3/...` directly with HTTP Basic auth.

**Browser session** — when `JIRA_TOKEN` is empty (e.g. the org blocks API
tokens), the tool drives a persistent Chrome profile at `JIRA_BROWSER_PROFILE`
(default `~/.lab-atlassian/browser-profile`) headlessly via Playwright and
calls the same REST endpoints through in-page `fetch()` — the user's session
cookie authenticates. Create/refresh the session once:

```bash
set -a; source ~/.lab-atlassian/jira.env; set +a
uv run --with 'httpx>=0.27.0' python3 \
    ~/.agents/skills/atlassian-tool/scripts/atlassian_tool.py \
    jira_login --params-json '{}'
```

A Chrome window opens; complete the Jira login (SSO/2FA included) and the op
prints the authenticated account and exits. The session then serves headless
reads until it expires — expiry surfaces as `401`/`403` with a "run
jira_login" hint. The tool re-execs itself under `uv run --with playwright`
automatically when playwright is missing, so callers injecting only `httpx`
(the resolver contract) still work. Set `ATLASSIAN_HEADFUL=1` to force a
visible window if a headless run hits Atlassian's bot check.

## Credential env file

`~/.lab-atlassian/jira.env`, mode `0600`:

```
JIRA_HOST=your-site.atlassian.net            # bare host, no scheme
JIRA_EMAIL=                                  # API-token backend
JIRA_TOKEN=                                  # API-token backend (empty = browser)
JIRA_BROWSER_PROFILE=~/.lab-atlassian/browser-profile
```

If a variable you need is empty, stop and ask the human for that exact value.
Never guess credentials. Never print the token.

## Invocation

```bash
set -a; source ~/.lab-atlassian/jira.env; set +a
uv run --with 'httpx>=0.27.0' python3 \
    ~/.agents/skills/atlassian-tool/scripts/atlassian_tool.py \
    <operation> --params-json '<json>'
```

Output is the Jira REST response verbatim as JSON on stdout. Failures exit
non-zero with `operation: <status> — <body snippet>` on stderr. Transient
failures (transport errors, `429`, `5xx`) retry up to 3 times and honour
`Retry-After`.

## Operations

| Operation | Params | Endpoint |
|---|---|---|
| `jira_myself` | `{}` | `GET /rest/api/3/myself` — connectivity/credential check |
| `jira_get_issue` | `issue_key`, `fields` (CSV, optional), `expand` (CSV, optional) | `GET /rest/api/3/issue/{key}` |
| `jira_get_comments` | `issue_key`, `limit` (50), `start_at` (0) | `GET /rest/api/3/issue/{key}/comment` |
| `jira_search` | `jql` (required), `fields` (CSV), `limit` (50), `next_page_token` | `GET /rest/api/3/search/jql` — returns `issues`, `isLast`, `nextPageToken` |
| `jira_get_attachment` | `attachment_id` (required), `output` (required file path) | `GET /rest/api/3/attachment/content/{id}` — writes the binary to `output`, returns `{filename, mimeType, size, output}` |
| `jira_login` | `timeout_seconds` (300) | Browser backend only — opens a window, waits for a manual Jira login, reports the account |

## Reading a ticket end to end

1. `jira_get_issue` with `fields=summary,status,description,attachment` —
   `description` returns **ADF** (Atlassian Document Format JSON). For rendered
   HTML add `"expand": "renderedFields"`.
2. `jira_get_comments` for the comment thread.
3. Images and files: the `attachment` field lists every upload with its numeric
   `id`, `filename`, `mimeType`, `size`. Images embedded inside a description
   appear as ADF `media` nodes referencing the same ids. Pass an id to
   `jira_get_attachment` with a safe `output` path — inside the protected
   evidence directory for lab work.

## Boundaries

- **Read-only.** No write transition, comment-post, or attachment-upload
  operation, deliberately. Jira writes for LAB work require separate human
  approval.
- The browser profile is a credential — it lives outside repos, dir mode
  `0700`, and must never be committed or copied into evidence.
- Attachment downloads require view permission on the issue; attachments
  inherit issue security.
- Never paste raw patient or clinical data from tickets into prompts, commits,
  or reports.
