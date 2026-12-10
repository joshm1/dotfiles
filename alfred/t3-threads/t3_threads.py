"""Alfred script filter listing active T3 Code threads across environments.

Runs under macOS's /usr/bin/python3 (3.9) with only the standard library.

``t3_threads.py [query]`` prints Alfred JSON from the cache and refreshes it in the
background when stale. ``t3_threads.py --refresh`` rebuilds the cache.

Each environment is read from its ``/api/orchestration/shell`` snapshot with a read-only
bearer token from ``t3 auth session issue`` (the remote's own CLI over SSH for linked
environments). A linked environment that SSH can't reach is read through this Mac's T3
server instead, over MCP, which lacks branch and worktree names.
"""

from __future__ import annotations

import base64
import binascii
import contextlib
import hashlib
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

BUNDLE_ID = "com.joshm1.t3-threads"
KEYCHAIN_SERVICE = BUNDLE_ID
TOKEN_LABEL = f"Alfred T3 threads ({socket.gethostname().split('.')[0]})"
TOKEN_TTL = "30d"
RENEW_BEFORE_SECONDS = 3 * 24 * 3600
STALE_AFTER_SECONDS = 10.0
REFRESH_LOCK_SECONDS = 60.0
SSH_RETRY_SECONDS = 3600.0
HTTP_TIMEOUT = 15.0
RERUN_SECONDS = 0.4
ORCHESTRATION_PROTOCOL = "2"
RUNNING_STATUSES = {"running", "starting", "preparing", "queued"}
TICKET = re.compile(r"(?<![A-Za-z0-9])([A-Za-z]{2,5})-(\d{1,6})(?![0-9])")

Json = dict[str, Any]


class Unauthorized(Exception):
    pass


class FetchError(Exception):
    pass


class SshUnavailable(FetchError):
    pass


# --- paths and processes ---------------------------------------------------------


def t3_home() -> Path:
    return Path(os.environ.get("T3CODE_HOME") or Path.home() / ".t3")


def cache_dir() -> Path:
    path = Path(
        os.environ.get("alfred_workflow_cache")
        or Path.home() / "Library" / "Caches" / "com.runningwithcrayons.Alfred" / BUNDLE_ID
    )
    path.mkdir(parents=True, exist_ok=True)
    return path


def tool_path() -> str:
    # The app links its current CLI into Homebrew's bin; ~/.t3/bin can hold a removed build's.
    extra = ["/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin", str(t3_home() / "bin")]
    return os.pathsep.join([*extra, os.environ.get("PATH", "")])


def t3_cli() -> str:
    found = shutil.which("t3", path=tool_path())
    if not found:
        raise FetchError("The t3 CLI isn't installed (open T3 Code once to install it)")
    return found


def run(args: list[str], stdin: str | None = None, timeout: float = 30) -> str:
    env = {**os.environ, "PATH": tool_path()}
    try:
        done = subprocess.run(
            args, input=stdin, capture_output=True, text=True, timeout=timeout, env=env
        )
    except (OSError, subprocess.TimeoutExpired) as e:
        raise FetchError(f"{Path(args[0]).name} failed: {e}") from e
    if done.returncode != 0:
        detail = (done.stderr or done.stdout).strip().splitlines()
        raise FetchError(detail[-1] if detail else f"{Path(args[0]).name} failed")
    return done.stdout


def read_json(path: Path) -> Any | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_json(path: Path, data: Any) -> None:
    tmp = path.with_name(f".{path.name}.{os.getpid()}")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    tmp.replace(path)


# --- keychain ----------------------------------------------------------------------


def keychain_get(account: str) -> Json | None:
    done = subprocess.run(
        ["/usr/bin/security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", account, "-w"],
        capture_output=True,
        text=True,
    )
    if done.returncode != 0:
        return None
    try:
        value = json.loads(done.stdout.strip())
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def keychain_put(account: str, value: Json) -> None:
    """Stores ``value`` without it ever appearing in a process's arguments."""
    payload = binascii.hexlify(json.dumps(value).encode()).decode()
    command = (
        f"add-generic-password -U -s {KEYCHAIN_SERVICE} -a {account} "
        f"-l {shlex.quote(BUNDLE_ID)} -X {payload}\n"
    )
    done = subprocess.run(
        ["/usr/bin/security", "-i"], input=command, capture_output=True, text=True
    )
    if done.returncode != 0:
        raise FetchError("Couldn't save the T3 token in the keychain")


# --- tokens ------------------------------------------------------------------------


def parse_time(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def token_fresh(stored: Json | None, now: float) -> bool:
    if not stored or not stored.get("token"):
        return False
    expires = parse_time(stored.get("expiresAt"))
    return expires is None or expires - now > RENEW_BEFORE_SECONDS


def issue_command() -> list[str]:
    return [
        "auth", "session", "issue",
        "--scope", "orchestration:read",
        "--ttl", TOKEN_TTL,
        "--label", TOKEN_LABEL,
        "--json",
    ]  # fmt: skip


def remote_shell(args: list[str]) -> str:
    """A command line for a remote login shell, whichever shell and PATH it has."""
    return 'PATH="$HOME/.t3/bin:/opt/homebrew/bin:$HOME/.local/bin:$PATH" t3 ' + " ".join(
        shlex.quote(arg) for arg in args
    )


def ssh(host: str, args: list[str], timeout: float = 20) -> str:
    command = ["/usr/bin/ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", host]
    try:
        return run([*command, remote_shell(args)], timeout=timeout)
    except FetchError as e:
        raise SshUnavailable(f"ssh {host}: {e}") from e


def issue_bearer(host: str | None) -> Json:
    """A read-only session from this Mac's T3 server, or ``host``'s over SSH."""
    output = run([t3_cli(), *issue_command()]) if host is None else ssh(host, issue_command())
    issued = json.loads(output[output.index("{") :])
    return {k: issued[k] for k in ("sessionId", "token", "expiresAt") if k in issued}


def revoke_bearer(host: str | None, session_id: str) -> None:
    args = ["auth", "session", "revoke", session_id]
    with contextlib.suppress(FetchError):
        run([t3_cli(), *args]) if host is None else ssh(host, args)


class Tokens:
    """Keychain-cached credentials, renewed before they expire or when refused."""

    def __init__(self, now: float) -> None:
        self.now = now

    def bearer(self, env_id: str, host: str | None, renew: bool = False) -> str:
        account = f"bearer:{env_id}"
        stored = keychain_get(account)
        if not renew and token_fresh(stored, self.now) and stored:
            return str(stored["token"])
        issued = issue_bearer(host)
        keychain_put(account, issued)
        if stored and stored.get("sessionId"):
            revoke_bearer(host, str(stored["sessionId"]))
        return str(issued["token"])

    def mcp(self, origin: str, renew: bool = False) -> str:
        account = "mcp:local"
        stored = keychain_get(account)
        if not renew and token_fresh(stored, self.now) and stored:
            return str(stored["token"])
        issued = mcp_sign_in(origin)
        keychain_put(account, issued)
        if stored and stored.get("token"):
            with contextlib.suppress(FetchError, Unauthorized):
                http_json(f"{origin}/oauth/mcp/revoke", form={"token": str(stored["token"])})
        return str(issued["token"])


def pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()
    digest = hashlib.sha256(verifier.encode()).digest()
    return verifier, base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def mcp_sign_in(origin: str) -> Json:
    """Signs in as a read-only MCP client, approved with a one-time local pairing code."""
    pairing = json.loads(
        run(
            [
                t3_cli(),
                "auth",
                "pairing",
                "create",
                "--scope",
                "orchestration:read",
                "--ttl",
                "5m",
                "--label",
                TOKEN_LABEL,
                "--json",
            ]
        )  # fmt: skip
    )
    redirect = "http://127.0.0.1/alfred-t3-threads/callback"
    client = http_json(
        f"{origin}/oauth/mcp/register",
        body={
            "client_name": TOKEN_LABEL,
            "redirect_uris": [redirect],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code"],
            "response_types": ["code"],
        },
    )
    verifier, challenge = pkce_pair()
    state = secrets.token_urlsafe(16)
    authorization = {
        "response_type": "code",
        "client_id": client["client_id"],
        "redirect_uri": redirect,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "state": state,
        "resource": f"{origin}/mcp",
    }
    decision = {"_tag": "pairing-code", "access": "read-only", "code": pairing["credential"]}
    approved = http_json(
        f"{origin}/oauth/mcp/decision", body={"authorization": authorization, "decision": decision}
    )
    query = dict(urllib.parse.parse_qsl(urllib.parse.urlparse(approved["redirectTo"]).query))
    if query.get("state") != state or "code" not in query:
        raise FetchError("T3 refused the sign-in")
    token = http_json(
        f"{origin}/oauth/mcp/token",
        form={
            "grant_type": "authorization_code",
            "code": query["code"],
            "redirect_uri": redirect,
            "client_id": client["client_id"],
            "code_verifier": verifier,
            "resource": f"{origin}/mcp",
        },
    )
    expires_at = datetime.fromtimestamp(time.time() + float(token["expires_in"]), timezone.utc)
    return {"token": token["access_token"], "expiresAt": expires_at.isoformat()}


# --- HTTP --------------------------------------------------------------------------


def http_json(
    url: str,
    body: Any | None = None,
    form: dict[str, str] | None = None,
    headers: dict[str, str] | None = None,
) -> Any:
    data: bytes | None = None
    all_headers = {"Accept": "application/json, text/event-stream", **(headers or {})}
    if form is not None:
        data = urllib.parse.urlencode(form).encode()
        all_headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif body is not None:
        data = json.dumps(body).encode()
        all_headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=all_headers)
    try:
        with urllib.request.urlopen(request, timeout=HTTP_TIMEOUT) as response:
            text = response.read().decode("utf-8")
            session = response.headers.get("mcp-session-id")
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise Unauthorized(url) from e
        raise FetchError(f"HTTP {e.code} from {urllib.parse.urlparse(url).netloc}") from e
    except (urllib.error.URLError, OSError) as e:
        reason = getattr(e, "reason", e)
        raise FetchError(f"{urllib.parse.urlparse(url).netloc} unreachable ({reason})") from e
    if not text:
        return {"_session": session}
    if not text.lstrip().startswith(("{", "[")):
        text = "\n".join(line[5:] for line in text.splitlines() if line.startswith("data:"))
    parsed = json.loads(text)
    if isinstance(parsed, dict) and session:
        parsed["_session"] = session
    return parsed


def fetch_snapshot(origin: str, token: str) -> Json:
    query = urllib.parse.urlencode({"omitIdleSubagents": "1", "omitOlderSettled": "1"})
    return http_json(
        f"{origin}/api/orchestration/shell?{query}",
        headers={
            "Authorization": f"Bearer {token}",
            "x-t3-orchestration-protocol": ORCHESTRATION_PROTOCOL,
        },
    )


class McpClient:
    def __init__(self, origin: str, token: str) -> None:
        self.url = f"{origin}/mcp"
        self.token = token
        self.session: str | None = None
        self.next_id = 0

    def _send(self, method: str, params: Json, notify: bool = False) -> Any:
        message: Json = {"jsonrpc": "2.0", "method": method, "params": params}
        if not notify:
            self.next_id += 1
            message["id"] = self.next_id
        headers = {"Authorization": f"Bearer {self.token}"}
        if self.session:
            headers["mcp-session-id"] = self.session
        reply = http_json(self.url, body=message, headers=headers)
        self.session = reply.get("_session") or self.session
        if "error" in reply:
            raise FetchError(str(reply["error"].get("message", "MCP error")))
        return reply.get("result")

    def start(self) -> None:
        info = {"name": BUNDLE_ID, "version": "1"}
        self._send(
            "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": info}
        )
        self._send("notifications/initialized", {}, notify=True)

    def tool(self, name: str, arguments: Json) -> Json:
        result = self._send("tools/call", {"name": name, "arguments": arguments})
        text = next((p.get("text", "") for p in result.get("content", []) if "text" in p), "")
        if result.get("isError"):
            detail = text
            with contextlib.suppress(ValueError, AttributeError):
                detail = json.loads(text).get("message", text)
            raise FetchError(detail or f"{name} failed")
        return result.get("structuredContent") or json.loads(text)


def fetch_over_mcp(origin: str, token: str, env_id: str) -> Json:
    client = McpClient(origin, token)
    client.start()
    projects: list[Json] = []
    cursor: int | None = 0
    while cursor is not None:
        page = client.tool("t3_project_list", {"environmentId": env_id, "cursor": cursor})
        projects.extend(page.get("projects", []))
        cursor = page.get("nextCursor")
    threads: list[Json] = []
    cursor = 0
    while cursor is not None:
        args = {"environmentId": env_id, "allProjects": True, "settled": False, "cursor": cursor}
        page = client.tool("t3_thread_list", {**args, "limit": 100})
        threads.extend(page.get("threads", []))
        cursor = page.get("nextCursor")
    return {"threads": threads, "projects": projects}


# --- normalizing -------------------------------------------------------------------


def tickets_in(*texts: str | None) -> list[str]:
    found: list[str] = []
    for text in texts:
        for prefix, number in TICKET.findall(text or ""):
            ticket = f"{prefix.upper()}-{number}"
            if ticket not in found:
                found.append(ticket)
    return found


def worktree_name(path: str | None) -> str | None:
    return Path(path).name if path else None


def pr_numbers(pull_requests: list[Json]) -> list[int]:
    """Open pull requests first, newest first within each group."""

    def state(pr: Json) -> str:
        return str((pr.get("snapshot") or {}).get("state") or pr.get("state") or "")

    ordered = sorted(pull_requests, key=lambda pr: int(pr.get("number") or 0), reverse=True)
    ordered.sort(key=lambda pr: state(pr) != "open")
    return [int(pr["number"]) for pr in ordered if pr.get("number")]


def project_names(projects: list[Json]) -> dict[str, str]:
    names: dict[str, str] = {}
    for project in projects:
        identity = project.get("repositoryIdentity") or {}
        names[str(project.get("id"))] = str(
            identity.get("displayName") or project.get("title") or ""
        )
    return names


def thread_state(thread: Json, now: float) -> str:
    snoozed_until = parse_time(thread.get("snoozedUntil"))
    if thread.get("pendingRuntimeRequest") or thread.get("status") == "waiting":
        return "waiting"
    if thread.get("status") in RUNNING_STATUSES or thread.get("activeRunId"):
        return "running"
    if snoozed_until and snoozed_until > now:
        return "snoozed"
    if thread.get("status") == "failed":
        return "failed"
    if thread.get("status") in ("interrupted", "cancelled"):
        return "stopped"
    return "idle"


def is_active(thread: Json) -> bool:
    if thread.get("settledAt") or thread.get("settled"):
        return False
    if thread.get("archivedAt") or thread.get("deletedAt") or thread.get("archived"):
        return False
    lineage = thread.get("lineage") or {}
    relationship = lineage.get("relationshipToParent") or thread.get("relationshipToParent")
    return relationship != "subagent"


def normalize(env: Json, snapshot: Json, now: float) -> list[Json]:
    names = project_names(snapshot.get("projects", []))
    rows: list[Json] = []
    for thread in snapshot.get("threads", []):
        if not is_active(thread):
            continue
        thread_id = str(thread.get("id") or thread.get("threadId"))
        project_id = str(thread.get("projectId") or "")
        repo = names.get(project_id) or names.get(project_id.split(":", 1)[-1], "")
        selection = thread.get("modelSelection") or {}
        branch = thread.get("branch")
        title = str(thread.get("title") or "Untitled thread")
        rows.append(
            {
                "envId": env["id"],
                "env": env["label"],
                "threadId": thread_id,
                "title": title,
                "repo": repo,
                "branch": branch,
                "worktree": worktree_name(thread.get("worktreePath")),
                "worktreePath": thread.get("worktreePath"),
                "tickets": tickets_in(branch, title),
                "prs": pr_numbers(thread.get("pullRequests") or []),
                "state": thread_state(thread, now),
                "pinned": bool(thread.get("pinnedAt") or thread.get("pinned")),
                "provider": selection.get("instanceId") or thread.get("providerInstanceId"),
                "model": selection.get("model") or thread.get("model"),
                "updatedAt": thread.get("updatedAt"),
            }
        )
    return rows


# --- refresh -----------------------------------------------------------------------


def local_origin() -> str:
    runtime = read_json(t3_home() / "userdata" / "server-runtime.json")
    if not isinstance(runtime, dict) or not runtime.get("origin"):
        raise FetchError("T3 Code isn't running on this Mac")
    return str(runtime["origin"])


def local_environment() -> Json:
    env_id = (t3_home() / "userdata" / "environment-id").read_text(encoding="utf-8").strip()
    label = run([t3_cli(), "environment", "name"]).strip() or "This Mac"
    return {"id": env_id, "label": label, "origin": local_origin(), "host": None}


def linked_environments() -> list[Json]:
    envs: list[Json] = []
    for link in json.loads(run([t3_cli(), "environment", "list", "--json"]) or "[]"):
        urls = link.get("urls") or []
        origin = str(urls[0]).rstrip("/") if urls else None
        envs.append(
            {
                "id": link["environmentId"],
                "label": link.get("label") or link["environmentId"][:8],
                "origin": origin,
                "host": urllib.parse.urlparse(origin).hostname if origin else None,
            }
        )
    return envs


def with_renewal(fetch: Callable[[str], Json], token: Callable[[bool], str]) -> Json:
    try:
        return fetch(token(False))
    except Unauthorized:
        return fetch(token(True))


class SshBackoff:
    """Remembers hosts SSH couldn't reach, so each refresh doesn't wait on them."""

    def __init__(self, path: Path, now: float) -> None:
        self.path = path
        self.now = now
        loaded = read_json(path)
        self.failed: dict[str, float] = loaded if isinstance(loaded, dict) else {}

    def blocked(self, host: str) -> bool:
        return self.now - self.failed.get(host, 0.0) < SSH_RETRY_SECONDS

    def record(self, host: str, ok: bool) -> None:
        if ok and host not in self.failed:
            return
        if ok:
            del self.failed[host]
        else:
            self.failed[host] = self.now
        write_json(self.path, self.failed)


def fetch_environment(env: Json, tokens: Tokens, backoff: SshBackoff, local: str) -> Json:
    host = env["host"]
    is_local = env["origin"] == local
    if is_local or (env["origin"] and host and not backoff.blocked(host)):
        try:
            snapshot = with_renewal(
                lambda token: fetch_snapshot(env["origin"], token),
                lambda renew: tokens.bearer(env["id"], None if is_local else host, renew),
            )
        except SshUnavailable:
            backoff.record(host, False)
        except FetchError:
            if is_local:
                raise
        else:
            if not is_local:
                backoff.record(host, True)
            return snapshot
    return with_renewal(
        lambda token: fetch_over_mcp(local, token, env["id"]),
        lambda renew: tokens.mcp(local, renew),
    )


def refresh(now: float | None = None) -> Json:
    now = time.time() if now is None else now
    tokens = Tokens(now)
    backoff = SshBackoff(cache_dir() / "ssh-backoff.json", now)
    result: Json = {"fetchedAt": now, "environments": [], "threads": []}
    try:
        local = local_environment()
    except (FetchError, OSError) as e:
        result["environments"].append({"label": "This Mac", "error": str(e)})
        write_json(cache_dir() / "threads.json", result)
        return result
    try:
        envs = [local, *linked_environments()]
    except (FetchError, ValueError) as e:
        envs = [local]
        result["environments"].append({"label": "Linked environments", "error": str(e)})

    def load(env: Json) -> tuple[Json, list[Json], str | None]:
        try:
            snapshot = fetch_environment(env, tokens, backoff, local["origin"])
            rows = normalize(env, snapshot, now)
            for row in rows:
                row["local"] = env is local
            return env, rows, None
        except (FetchError, Unauthorized, ValueError, KeyError) as e:
            return env, [], str(e) or type(e).__name__

    with ThreadPoolExecutor(max_workers=len(envs)) as pool:
        for env, rows, error in pool.map(load, envs):
            result["environments"].append({"id": env["id"], "label": env["label"], "error": error})
            result["threads"].extend(rows)
    result["threads"].sort(key=lambda row: str(row.get("updatedAt") or ""), reverse=True)
    write_json(cache_dir() / "threads.json", result)
    return result


@contextlib.contextmanager
def refresh_lock() -> Iterator[bool]:
    lock = cache_dir() / "refresh.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            stale = time.time() - lock.stat().st_mtime > REFRESH_LOCK_SECONDS
        except OSError:
            stale = True
        if stale:
            with contextlib.suppress(OSError):
                lock.unlink()
        yield False
        return
    os.close(fd)
    try:
        yield True
    finally:
        with contextlib.suppress(OSError):
            lock.unlink()


def refreshing() -> bool:
    lock = cache_dir() / "refresh.lock"
    try:
        return time.time() - lock.stat().st_mtime < REFRESH_LOCK_SECONDS
    except OSError:
        return False


def start_background_refresh() -> None:
    subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "--refresh"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )


# --- searching ---------------------------------------------------------------------

FIELD_WEIGHTS = (
    ("title", 1.0),
    ("tickets", 1.0),
    ("prs", 1.0),
    ("branch", 0.9),
    ("worktree", 0.8),
    ("repo", 0.8),
    ("env", 0.7),
)


def search_fields(row: Json) -> list[tuple[str, float]]:
    values: list[tuple[str, float]] = []
    for field, weight in FIELD_WEIGHTS:
        value = row.get(field)
        if isinstance(value, list):
            values.extend((str(v).lower(), weight) for v in value)
        elif value:
            values.append((str(value).lower(), weight))
    return values


def osa_distance(a: str, b: str) -> int:
    """Edit distance counting an adjacent swap as one edit."""
    previous2: list[int] = []
    previous = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        current = [i] + [0] * len(b)
        for j in range(1, len(b) + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            current[j] = min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                current[j] = min(current[j], previous2[j - 2] + 1)
        previous2, previous = previous, current
    return previous[len(b)]


def subsequence_span(word: str, text: str) -> int | None:
    """Length of the shortest stretch of ``text`` holding ``word``'s letters in order."""
    best: int | None = None
    start = text.find(word[0])
    while start != -1:
        position = start
        for char in word[1:]:
            position = text.find(char, position + 1)
            if position == -1:
                return best
        span = position - start + 1
        best = span if best is None else min(best, span)
        start = text.find(word[0], start + 1)
    return best


def word_score(word: str, text: str) -> float:
    """How well one query word matches one field, from 0 (no match) to 1."""
    index = text.find(word)
    if index != -1:
        at_boundary = index == 0 or not text[index - 1].isalnum()
        return 1.0 if at_boundary else 0.9
    if word.isdigit():
        return 0.0
    span = subsequence_span(word, text)
    if span is not None and span <= max(len(word) * 3, len(word) + 4):
        return 0.4 + 0.3 * len(word) / span
    allowed = 2 if len(word) >= 8 else 1 if len(word) >= 5 else 0
    if allowed:
        best = allowed + 1
        for token in re.split(r"[^a-z0-9]+", text):
            for length in range(len(word) - 1, len(word) + 2):
                if length <= len(token):
                    best = min(best, osa_distance(word, token[:length]))
        if best <= allowed:
            return 0.45 - 0.1 * best
    return 0.0


def score(row: Json, words: list[str]) -> float:
    fields = search_fields(row)
    total = 0.0
    for word in words:
        best = max((word_score(word, text) * weight for text, weight in fields), default=0.0)
        if best == 0.0:
            return 0.0
        total += best
    return total / len(words)


def search(rows: list[Json], query: str) -> list[Json]:
    words = [w.lstrip("#") for w in query.lower().split() if w.lstrip("#")]
    if not words:
        return rows
    scored = [(score(row, words), row) for row in rows]
    matches = [(s, row) for s, row in scored if s > 0]
    matches.sort(key=lambda pair: str(pair[1].get("updatedAt") or ""), reverse=True)
    matches.sort(key=lambda pair: round(pair[0], 1), reverse=True)
    return [row for _, row in matches]


# --- Alfred output -----------------------------------------------------------------

STATE_LABELS = {
    "running": "Working",
    "waiting": "Needs input",
    "failed": "Failed",
    "stopped": "Stopped",
    "snoozed": "Snoozed",
}


def relative_age(timestamp: str | None, now: float) -> str:
    then = parse_time(timestamp)
    if then is None:
        return ""
    seconds = max(0.0, now - then)
    for unit, size in (("w", 604800), ("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{int(seconds // size)}{unit}"
    return "now"


def deeplink(row: Json, scheme: str) -> str:
    env = urllib.parse.quote(row["envId"], safe="")
    thread = urllib.parse.quote(row["threadId"], safe="")
    return f"{scheme}://threads/{env}/{thread}"


def web_link(row: Json) -> str:
    env = urllib.parse.quote(row["envId"], safe="")
    thread = urllib.parse.quote(row["threadId"], safe="")
    return f"https://app.t3.codes/threads/{env}/{thread}"


def repo_labels(rows: list[Json]) -> dict[str, str]:
    """Each repo's bare name, keeping the owner only where two repos share a name."""
    repos = {str(row["repo"]) for row in rows if row.get("repo")}
    owners: dict[str, set[str]] = {}
    for repo in repos:
        owners.setdefault(repo.rsplit("/", 1)[-1], set()).add(repo)
    return {
        repo: repo if len(owners[repo.rsplit("/", 1)[-1]]) > 1 else repo.rsplit("/", 1)[-1]
        for repo in repos
    }


def subtitle(row: Json, now: float, labels: dict[str, str] | None = None) -> str:
    parts: list[str] = []
    if row.get("repo"):
        parts.append((labels or {}).get(row["repo"], row["repo"]))
    branch, worktree = row.get("branch"), row.get("worktree")
    if branch and worktree and worktree != branch.replace("/", "-"):
        parts.append(f"{branch} ({worktree})")
    elif branch or worktree:
        parts.append(branch or worktree)
    parts.append(row["env"])
    prs = row.get("prs") or []
    if prs:
        parts.append(f"#{prs[0]}" + (f" +{len(prs) - 1}" if len(prs) > 1 else ""))
    status = STATE_LABELS.get(row.get("state", ""))
    age = relative_age(row.get("updatedAt"), now)
    parts.append(" ".join(p for p in (status, age) if p))
    return " · ".join(p for p in parts if p)


def icon(name: str) -> Json:
    return {"path": f"icons/{name}.png"}


def handoff_mod(row: Json, handoff: Json | None) -> Json | None:
    """The ⌃ action that passes a thread's worktree to another workflow, when one is set up."""
    if not handoff:
        return None
    path = row.get("worktreePath")
    if not path or not row.get("local"):
        return {"subtitle": "No worktree on this Mac", "valid": False}
    return {"arg": path, "subtitle": f"{handoff['label']}: {row.get('worktree') or path}"}


def handoff_config(env: dict[str, str]) -> Json | None:
    workflow, trigger = env.get("ctrl_workflow", "").strip(), env.get("ctrl_trigger", "").strip()
    if not workflow or not trigger:
        return None
    return {"label": env.get("ctrl_label", "").strip() or f"Open in {workflow}"}


def thread_item(
    row: Json,
    now: float,
    scheme: str,
    labels: dict[str, str] | None = None,
    handoff: Json | None = None,
) -> Json:
    web = web_link(row)
    model = " · ".join(str(p) for p in (row.get("provider"), row.get("model")) if p)
    item: Json = {
        "uid": f"{row['envId']}/{row['threadId']}",
        "title": ("📌 " if row.get("pinned") else "") + row["title"],
        "subtitle": subtitle(row, now, labels),
        "arg": deeplink(row, scheme),
        "autocomplete": row["title"],
        "icon": icon(row.get("state") or "idle"),
        "variables": {"web_url": web},
        "text": {"copy": web, "largetype": row["title"]},
        "quicklookurl": web,
        "mods": {
            "cmd": {"arg": web, "subtitle": f"Copy {web}"},
            "alt": {"subtitle": model or "Unknown model", "valid": False},
        },
    }
    ctrl = handoff_mod(row, handoff)
    if ctrl:
        item["mods"]["ctrl"] = ctrl
    return item


def render(
    cache: Json | None,
    query: str,
    now: float,
    busy: bool,
    scheme: str,
    handoff: Json | None = None,
) -> Json:
    items: list[Json] = []
    if cache is None:
        items.append(
            {
                "title": "Loading T3 threads…",
                "subtitle": "Reading this Mac's and linked environments' threads",
                "valid": False,
                "icon": icon("running"),
            }
        )
    else:
        threads = cache.get("threads", [])
        labels = repo_labels(threads)
        rows = search(threads, query)
        items.extend(thread_item(row, now, scheme, labels, handoff) for row in rows)
        if not rows:
            items.append(
                {
                    "title": "No matching threads" if query.strip() else "No active threads",
                    "subtitle": f"Searched {len(cache.get('threads', []))} active threads",
                    "valid": False,
                    "icon": icon("idle"),
                }
            )
        for env in cache.get("environments", []):
            if env.get("error"):
                items.append(
                    {
                        "title": f"{env['label']}: couldn't load threads",
                        "subtitle": env["error"],
                        "valid": False,
                        "icon": icon("failed"),
                    }
                )
    output: Json = {"items": items, "skipknowledge": True}
    if busy:
        output["rerun"] = RERUN_SECONDS
    return output


def script_filter(query: str) -> Json:
    now = time.time()
    cache = read_json(cache_dir() / "threads.json")
    cache = cache if isinstance(cache, dict) else None
    busy = refreshing()
    stale = cache is None or now - float(cache.get("fetchedAt", 0)) > STALE_AFTER_SECONDS
    if stale and not busy:
        start_background_refresh()
        busy = True
    scheme = os.environ.get("url_scheme") or "t3code"
    return render(cache, query, now, busy, scheme, handoff_config(dict(os.environ)))


def main(argv: list[str]) -> int:
    if argv[:1] == ["--refresh"]:
        with refresh_lock() as acquired:
            if acquired:
                refresh()
        return 0
    sys.stdout.write(json.dumps(script_filter(" ".join(argv))))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
