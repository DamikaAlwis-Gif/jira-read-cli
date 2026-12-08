#!/usr/bin/env python3
"""Read-only Jira Cloud CLI.

Invocation contract (used by agent tooling and directly):

    set -a; source "$LAB_ATLASSIAN_ENV_FILE"; set +a
    uv run --with 'httpx>=0.27.0' python3 atlassian_tool.py \
        <operation> --params-json '<json>'

The Jira REST response is printed verbatim as JSON on stdout. Errors go to
stderr and exit non-zero. Credentials are never printed.

Backends (chosen automatically):

    API token   JIRA_HOST + JIRA_EMAIL + JIRA_TOKEN set in the sourced env file
                -> HTTP Basic auth against /rest/api/3. Preferred.

    Browser     JIRA_TOKEN empty -> a persistent Playwright Chrome profile
                (JIRA_BROWSER_PROFILE, default ~/.lab-atlassian/browser-profile)
                is reused headlessly and the Jira REST API is called via
                in-page fetch() with the session cookie. One manual login via
                the `jira_login` operation keeps it alive until the session
                expires. Used when the org blocks API tokens.

Credential env file variables:

    JIRA_HOST            bare host, e.g. your-site.atlassian.net
    JIRA_EMAIL           Atlassian account email          (API-token backend)
    JIRA_TOKEN           API token                        (API-token backend)
    JIRA_BROWSER_PROFILE persistent Chrome profile dir    (browser backend)
    ATLASSIAN_HEADFUL    "1" forces a visible window       (browser backend)

Operations (all read-only):

    jira_myself          {}
    jira_get_issue       {"issue_key": "PROJ-123",
                          "fields": "summary,status,description,attachment",
                          "expand": "renderedFields"}
    jira_get_comments    {"issue_key": "PROJ-123", "limit": 50, "start_at": 0}
    jira_search          {"jql": "...", "fields": "summary,status",
                          "limit": 100, "next_page_token": "..."}
    jira_get_attachment  {"attachment_id": "12345",
                          "output": "/protected/evidence/dir/file.png"}
    jira_login           {"timeout_seconds": 300}  (browser backend only;
                          opens a window, waits for manual Jira login)
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import re
import shutil
import sys
import time
import urllib.parse

API_PREFIX = "/rest/api/3"
ISSUE_KEY_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]{0,19}-\d{1,10}$")
MAX_ATTEMPTS = 3
RETRY_BASE_MS = 400
MAX_RETRY_AFTER_S = 30
DEFAULT_PROFILE = os.path.expanduser("~/.lab-atlassian/browser-profile")
BOOTSTRAP_FLAG = "ATLASSIAN_TOOL_BOOTSTRAPPED"


def die(message: str):
    raise SystemExit(message)


def host() -> str:
    value = os.environ.get("JIRA_HOST", "").strip()
    if not value:
        die("Missing JIRA_HOST in the sourced credential env file.")
    return re.sub(r"^https?://", "", value).rstrip("/")


def bootstrap_playwright():
    """Re-exec under `uv run --with playwright` when the browser backend is
    needed but playwright is not importable (the team's callers only inject
    httpx). The BOOTSTRAP_FLAG guards against re-exec loops."""
    if os.environ.get(BOOTSTRAP_FLAG):
        return
    uv = shutil.which("uv") or os.environ.get("LAB_UV_BIN") or ""
    if not uv:
        die(
            "Browser backend needs playwright but `uv` was not found on PATH. "
            "Install playwright where this interpreter can import it, or put uv on PATH."
        )
    env = dict(os.environ)
    env[BOOTSTRAP_FLAG] = "1"
    argv = [
        uv, "run",
        "--with", "httpx>=0.27.0",
        "--with", "playwright>=1.40",
        "python3", os.path.abspath(__file__),
    ] + sys.argv[1:]
    os.execvpe(uv, argv, env)


def retry_delay_seconds(attempt: int, retry_after: str | None) -> float:
    fallback = RETRY_BASE_MS * 2 ** (attempt - 1) / 1000
    if retry_after is None:
        return fallback
    try:
        secs = float(retry_after)
    except ValueError:
        return fallback
    if 0 < secs <= MAX_RETRY_AFTER_S:
        return secs
    return fallback


def require_issue_key(params: dict) -> str:
    key = str(params.get("issue_key") or "").strip().upper()
    if not ISSUE_KEY_PATTERN.match(key):
        die(f"Invalid issue_key: {params.get('issue_key')!r} (expected e.g. PROJ-123)")
    return key


def csv(params: dict, name: str) -> str | None:
    value = params.get(name)
    if value is None or str(value).strip() == "":
        return None
    return str(value).strip()


# ---------------------------------------------------------------- API backend

class ApiBackend:
    def __init__(self):
        import httpx

        email = os.environ.get("JIRA_EMAIL", "").strip()
        token = os.environ.get("JIRA_TOKEN", "").strip()
        missing = [n for n, v in (("JIRA_EMAIL", email), ("JIRA_TOKEN", token)) if not v]
        if missing:
            die("Missing " + ", ".join(missing) + " in the sourced credential env file.")
        auth = "Basic " + base64.b64encode(f"{email}:{token}".encode()).decode()
        self._client = httpx.Client(
            base_url=f"https://{host()}",
            headers={"Authorization": auth, "Accept": "application/json"},
            timeout=httpx.Timeout(60.0, connect=10.0),
            follow_redirects=True,
        )

    def close(self):
        self._client.close()

    def get(self, path: str, params: dict, operation: str):
        import httpx

        response = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = self._client.get(path, params=params)
            except httpx.TransportError as exc:
                if attempt == MAX_ATTEMPTS:
                    die(f"{operation}: transport failed after {MAX_ATTEMPTS} attempts — {exc}")
                time.sleep(retry_delay_seconds(attempt, None))
                continue
            if response.status_code == 429 or response.status_code >= 500:
                if attempt == MAX_ATTEMPTS:
                    die(f"{operation}: {response.status_code} after {MAX_ATTEMPTS} attempts — {response.text[:300]}")
                time.sleep(retry_delay_seconds(attempt, response.headers.get("retry-after")))
                continue
            if not response.is_success:
                die(f"{operation}: {response.status_code} — {response.text[:300]}")
            return response
        die(f"{operation}: unreachable")

    def get_json(self, path: str, params: dict, operation: str) -> dict:
        response = self.get(path, params, operation)
        try:
            return response.json()
        except ValueError:
            die(f"{operation}: non-JSON response — {response.text[:300]}")


# ------------------------------------------------------------ Browser backend

FETCH_JSON_JS = """
async (a) => {
  const res = await fetch(a.path, {headers: {Accept: 'application/json'}, credentials: 'include'});
  const text = await res.text();
  return {status: res.status, redirected: res.redirected, url: res.url,
          retryAfter: res.headers.get('retry-after'), body: text};
}
"""


class BrowserBackend:
    """Calls the Jira REST API via in-page fetch() inside a persistent,
    already-authenticated Chrome profile. Same-origin, so the session cookie
    rides along; no token anywhere."""

    def __init__(self):
        bootstrap_playwright()
        from playwright.sync_api import sync_playwright

        profile = os.environ.get("JIRA_BROWSER_PROFILE", DEFAULT_PROFILE)
        if not os.path.isdir(profile):
            die(
                f"Browser profile not found: {profile}\n"
                "Run the login op once to create it: "
                "atlassian_tool.py jira_login --params-json '{}'"
            )
        self._pw = sync_playwright().start()
        headless = os.environ.get("ATLASSIAN_HEADFUL", "") != "1"
        try:
            self._context = self._pw.chromium.launch_persistent_context(
                profile,
                channel="chrome",
                headless=headless,
                args=["--disable-blink-features=AutomationControlled"],
            )
        except Exception as exc:  # system chrome missing -> bundled chromium
            try:
                self._context = self._pw.chromium.launch_persistent_context(
                    profile,
                    headless=headless,
                    args=["--disable-blink-features=AutomationControlled"],
                )
            except Exception as exc2:
                die(f"Could not launch Chrome/Chromium: {exc2}\n(first attempt: {exc})")
        self._page = self._context.pages[0] if self._context.pages else self._context.new_page()
        self._page.goto(f"https://{host()}/", wait_until="domcontentloaded", timeout=45000)
        self._check_session()

    def close(self):
        try:
            self._context.close()
        finally:
            self._pw.stop()

    def _probe_myself(self) -> dict:
        return self._page.evaluate(FETCH_JSON_JS, {"path": f"{API_PREFIX}/myself"})

    @staticmethod
    def _json_ok(result: dict) -> bool:
        try:
            return isinstance(json.loads(result.get("body") or ""), dict)
        except ValueError:
            return False

    def _check_session(self):
        probe = self._probe_myself()
        status = int(probe.get("status") or 0)
        hint = "run: atlassian_tool.py jira_login --params-json '{}'"
        if status == 200 and not probe.get("redirected") and self._json_ok(probe):
            return
        if status in (401, 403) or probe.get("redirected"):
            die(f"Jira session is not authenticated ({status}). {hint}")
        url = self._page.url
        if "login" in url or "id.atlassian.com" in url:
            die(f"Browser landed on a login page ({url}). {hint}")
        die(f"Jira session check returned {status} on {url}. {hint}")

    def _fetch(self, script: str, path: str, operation: str,
               check_redirect: bool = False) -> dict:
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                result = self._page.evaluate(script, {"path": path})
            except Exception as exc:
                if attempt == MAX_ATTEMPTS:
                    die(f"{operation}: browser fetch failed after {MAX_ATTEMPTS} attempts — {exc}")
                time.sleep(RETRY_BASE_MS * 2 ** (attempt - 1) / 1000)
                continue
            status = int(result.get("status") or 0)
            if status in (401, 403) or (check_redirect and result.get("redirected")):
                die(
                    f"{operation}: {status} — Jira session expired or was rejected. "
                    "Run: atlassian_tool.py jira_login --params-json '{}'"
                )
            if status == 429 or status >= 500:
                if attempt == MAX_ATTEMPTS:
                    die(f"{operation}: {status} after {MAX_ATTEMPTS} attempts — {result.get('body', '')[:300]}")
                time.sleep(retry_delay_seconds(attempt, result.get("retryAfter")))
                continue
            if status < 200 or status >= 300:
                die(f"{operation}: {status} — {str(result.get('body', ''))[:300]}")
            return result
        die(f"{operation}: unreachable")

    def _query(self, path: str, params: dict) -> str:
        query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        return f"{path}?{query}" if query else path

    def get_json(self, path: str, params: dict, operation: str) -> dict:
        result = self._fetch(FETCH_JSON_JS, self._query(path, params),
                             operation, check_redirect=True)
        try:
            return json.loads(result["body"])
        except (ValueError, TypeError):
            die(f"{operation}: non-JSON response — {str(result.get('body', ''))[:300]}")

    def get_binary(self, path: str, operation: str) -> tuple[bytes, dict]:
        """Binary download via the browser context's own request stack.

        In-page fetch() cannot be used here: the attachment/content endpoint
        302-redirects cross-origin to api.media.atlassian.com, which fails
        CORS. context.request follows redirects, carries the profile's
        cookies, and has no CORS restrictions."""
        url = f"https://{host()}{path}"
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = self._context.request.get(url, max_redirects=10)
            except Exception as exc:
                if attempt == MAX_ATTEMPTS:
                    die(f"{operation}: browser request failed after {MAX_ATTEMPTS} attempts — {exc}")
                time.sleep(RETRY_BASE_MS * 2 ** (attempt - 1) / 1000)
                continue
            status = response.status
            if status in (401, 403):
                die(
                    f"{operation}: {status} — Jira session expired or was rejected. "
                    "Run: atlassian_tool.py jira_login --params-json '{}'"
                )
            if status == 429 or status >= 500:
                if attempt == MAX_ATTEMPTS:
                    die(f"{operation}: {status} after {MAX_ATTEMPTS} attempts")
                time.sleep(retry_delay_seconds(attempt, response.headers.get("retry-after")))
                continue
            if status < 200 or status >= 300:
                die(f"{operation}: {status} — {response.text()[:300]}")
            return response.body(), {
                "mime": response.headers.get("content-type", ""),
                "disposition": response.headers.get("content-disposition", ""),
            }
        die(f"{operation}: unreachable")


# ------------------------------------------------------------- shared helpers

def parse_params(args) -> dict:
    try:
        params = json.loads(args.params_json)
    except json.JSONDecodeError as exc:
        die(f"--params-json is not valid JSON: {exc}")
    if not isinstance(params, dict):
        die("--params-json must decode to a JSON object")
    return params


def write_output(path: str, content: bytes):
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    with open(path, "wb") as handle:
        handle.write(content)
    return os.path.abspath(path)


def filename_from_disposition(disposition: str) -> str:
    match = re.search(r"filename\*?=(?:UTF-8'')?\"?([^\";]+)", disposition or "")
    return match.group(1).strip() if match else ""


def op_jira_login(_backend, params: dict) -> dict:
    """Headful-only op: opens the persistent profile, waits for a manual Jira
    login to succeed, then reports the authenticated account."""
    bootstrap_playwright()
    from playwright.sync_api import Error as PWError
    from playwright.sync_api import sync_playwright

    profile = os.environ.get("JIRA_BROWSER_PROFILE", DEFAULT_PROFILE)
    os.makedirs(profile, exist_ok=True)
    os.chmod(profile, 0o700)
    timeout_ms = int(params.get("timeout_seconds", 300)) * 1000
    with sync_playwright() as pw:
        try:
            context = pw.chromium.launch_persistent_context(
                profile, channel="chrome", headless=False,
                args=["--disable-blink-features=AutomationControlled"],
            )
        except Exception:
            context = pw.chromium.launch_persistent_context(
                profile, headless=False,
                args=["--disable-blink-features=AutomationControlled"],
            )
        page = context.pages[0] if context.pages else context.new_page()
        page.goto(f"https://{host()}/", wait_until="domcontentloaded", timeout=60000)
        print(
            f"Complete the Jira login in the opened window "
            f"(waiting up to {timeout_ms // 1000}s)...",
            file=sys.stderr,
        )
        deadline = time.time() + timeout_ms / 1000
        while time.time() < deadline:
            try:
                result = page.evaluate(FETCH_JSON_JS, {"path": f"{API_PREFIX}/myself"})
            except PWError as exc:
                if "closed" in str(exc).lower():
                    context.close()
                    die("Login window was closed before authentication completed.")
                # Navigation races (execution context destroyed, frame detached)
                # are transient while SSO redirects — keep polling.
                print(f"probe during navigation: {str(exc)[:120]} — retrying", file=sys.stderr)
                time.sleep(2)
                continue
            if (
                int(result.get("status") or 0) == 200
                and not result.get("redirected")
                and BrowserBackend._json_ok(result)
            ):
                context.close()
                return {"authenticated": True, "profile": profile,
                        "account": json.loads(result["body"])}
            time.sleep(3)
        context.close()
        die(f"Jira login was not completed within {timeout_ms // 1000}s.")


# -------------------------------------------------------------------- ops

def op_jira_myself(backend, params: dict) -> dict:
    return backend.get_json(f"{API_PREFIX}/myself", {}, "jira_myself")


def op_jira_get_issue(backend, params: dict) -> dict:
    key = require_issue_key(params)
    query = {name: csv(params, name) for name in ("fields", "expand")}
    return backend.get_json(f"{API_PREFIX}/issue/{key}",
                            {k: v for k, v in query.items() if v}, "jira_get_issue")


def op_jira_get_comments(backend, params: dict) -> dict:
    key = require_issue_key(params)
    query = {"startAt": int(params.get("start_at", 0)),
             "maxResults": int(params.get("limit", 50))}
    return backend.get_json(f"{API_PREFIX}/issue/{key}/comment", query, "jira_get_comments")


def op_jira_search(backend, params: dict) -> dict:
    jql = str(params.get("jql") or "").strip()
    if not jql:
        die("jira_search requires params.jql")
    query = {"jql": jql, "maxResults": int(params.get("limit", 50)),
             "fields": csv(params, "fields"), "nextPageToken": csv(params, "next_page_token")}
    return backend.get_json(f"{API_PREFIX}/search/jql",
                            {k: v for k, v in query.items() if v is not None}, "jira_search")


def op_jira_get_attachment(backend, params: dict) -> dict:
    attachment_id = str(params.get("attachment_id") or "").strip()
    if not attachment_id.isdigit():
        die(f"Invalid attachment_id: {params.get('attachment_id')!r} (numeric id expected)")
    output = str(params.get("output") or "").strip()
    if not output:
        die("jira_get_attachment requires params.output (a file path to write)")
    path = f"{API_PREFIX}/attachment/content/{attachment_id}"
    if isinstance(backend, BrowserBackend):
        content, meta = backend.get_binary(path, "jira_get_attachment")
        written = write_output(output, content)
        return {"attachmentId": attachment_id, "output": written,
                "filename": filename_from_disposition(meta.get("disposition", "")),
                "mimeType": meta.get("mime", ""), "size": len(content)}
    response = backend.get(path, {}, "jira_get_attachment")
    written = write_output(output, response.content)
    return {"attachmentId": attachment_id, "output": written,
            "filename": filename_from_disposition(response.headers.get("content-disposition", "")),
            "mimeType": response.headers.get("content-type", ""), "size": len(response.content)}


OPERATIONS = {
    "jira_myself": op_jira_myself,
    "jira_get_issue": op_jira_get_issue,
    "jira_get_comments": op_jira_get_comments,
    "jira_search": op_jira_search,
    "jira_get_attachment": op_jira_get_attachment,
    "jira_login": op_jira_login,
}


def main() -> int:
    parser = argparse.ArgumentParser(description="Read-only Jira Cloud CLI")
    parser.add_argument("operation", choices=sorted(OPERATIONS))
    parser.add_argument("--params-json", default="{}")
    args = parser.parse_args()
    params = parse_params(args)
    if args.operation == "jira_login":
        print(json.dumps(op_jira_login(None, params), indent=2))
        return 0
    if os.environ.get("JIRA_TOKEN", "").strip():
        backend = ApiBackend()
    else:
        backend = BrowserBackend()
    try:
        result = OPERATIONS[args.operation](backend, params)
    finally:
        backend.close()
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
