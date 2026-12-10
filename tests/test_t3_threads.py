from __future__ import annotations

import importlib.util
import json
import plistlib
import sys
import zipfile
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from dotfiles_scripts import build_alfred_workflow, setup_launcher

WORKFLOW = Path(__file__).resolve().parent.parent / "alfred" / "t3-threads"
NOW = 1_800_000_000.0  # 2027-01-15T08:00:00Z
ENV = {"id": "env-local", "label": "Mutiny"}


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("t3_threads", WORKFLOW / "t3_threads.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["t3_threads"] = module
    spec.loader.exec_module(module)
    return module


t3 = _load()


def _iso(seconds_ago: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(NOW - seconds_ago, timezone.utc).isoformat()


def _thread(**fields: Any) -> dict[str, Any]:
    thread: dict[str, Any] = {
        "id": "t1",
        "projectId": "p1",
        "title": "Fix PostHog inbox report",
        "branch": "jm/epd-10689-fix-posthog-inbox-report",
        "worktreePath": "/Users/josh/.t3/worktrees/mutiny-frontend/jm-fe4b5759",
        "status": "completed",
        "settledAt": None,
        "archivedAt": None,
        "deletedAt": None,
        "snoozedUntil": None,
        "pinnedAt": None,
        "activeRunId": None,
        "pendingRuntimeRequest": None,
        "lineage": {"relationshipToParent": None},
        "modelSelection": {"instanceId": "claudeAgent", "model": "claude-opus-5-5"},
        "pullRequests": [],
        "updatedAt": _iso(3600),
    }
    thread.update(fields)
    return thread


PROJECTS = [
    {
        "id": "p1",
        "title": "mutiny-frontend",
        "repositoryIdentity": {"displayName": "MutinyHQ/mutiny-frontend"},
    }
]


def _rows(*threads: dict[str, Any], env: dict[str, str] = ENV) -> list[dict[str, Any]]:
    return t3.normalize(env, {"threads": list(threads), "projects": PROJECTS}, NOW)


def test_tickets_are_extracted_once_and_upper_cased() -> None:
    assert t3.tickets_in("jm/epd-10689-fix", "EPD-10689: fix and ENG-12") == [
        "EPD-10689",
        "ENG-12",
    ]
    assert t3.tickets_in("release-2026", None) == []


def test_normalize_keeps_only_active_top_level_threads() -> None:
    rows = _rows(
        _thread(id="active"),
        _thread(id="settled", settledAt=_iso(60)),
        _thread(id="archived", archivedAt=_iso(60)),
        _thread(id="child", lineage={"relationshipToParent": "subagent"}),
    )
    assert [row["threadId"] for row in rows] == ["active"]
    row = rows[0]
    assert row["repo"] == "MutinyHQ/mutiny-frontend"
    assert row["worktree"] == "jm-fe4b5759"
    assert row["tickets"] == ["EPD-10689"]
    assert (row["provider"], row["model"]) == ("claudeAgent", "claude-opus-5-5")


def test_normalize_reads_mcp_shaped_threads() -> None:
    thread = {
        "threadId": "t9",
        "projectId": "mcp:p1",
        "title": "Remote thread",
        "status": "running",
        "settled": False,
        "providerInstanceId": "codex",
        "model": "gpt-6.2-sol",
        "pullRequests": [{"number": 7, "state": "open"}],
        "updatedAt": _iso(10),
    }
    (row,) = _rows(thread)
    assert (row["threadId"], row["repo"], row["state"]) == (
        "t9",
        "MutinyHQ/mutiny-frontend",
        "running",
    )
    assert (row["branch"], row["prs"], row["model"]) == (None, [7], "gpt-6.2-sol")


@pytest.mark.parametrize(
    ("fields", "state"),
    [
        ({"status": "running"}, "running"),
        ({"activeRunId": "run-1"}, "running"),
        ({"pendingRuntimeRequest": {"kind": "approval"}}, "waiting"),
        ({"snoozedUntil": _iso(-3600)}, "snoozed"),
        ({"snoozedUntil": _iso(3600)}, "idle"),
        ({"status": "failed"}, "failed"),
        ({"status": "interrupted"}, "stopped"),
        ({}, "idle"),
    ],
)
def test_thread_state(fields: dict[str, Any], state: str) -> None:
    assert t3.thread_state(_thread(**fields), NOW) == state


def test_pull_requests_list_open_ones_first() -> None:
    prs = [
        {"number": 10, "snapshot": {"state": "merged"}},
        {"number": 12, "snapshot": {"state": "open"}},
        {"number": 11, "snapshot": {"state": "open"}},
    ]
    assert t3.pr_numbers(prs) == [12, 11, 10]


def _search_set() -> list[dict[str, Any]]:
    return _rows(
        _thread(id="posthog", updatedAt=_iso(100)),
        _thread(
            id="diarize",
            title="Add Recall.ai stream diarization",
            branch="t3/recall-audio-stream-diarization",
            worktreePath=None,
            pullRequests=[{"number": 15329, "state": "open"}],
            updatedAt=_iso(50),
        ),
        _thread(
            id="dotfiles",
            projectId="p2",
            title="Restore emoji shortcut",
            branch="main",
            worktreePath=None,
            updatedAt=_iso(10),
        ),
    ) + _rows(
        _thread(
            id="office",
            title="Zoom-based Gong replacement",
            branch="jm/zoom-gong",
            worktreePath=None,
        ),
        env={"id": "env-office", "label": "Office"},
    )


def _ids(rows: list[dict[str, Any]]) -> list[str]:
    return [row["threadId"] for row in rows]


@pytest.mark.parametrize(
    ("query", "expected"),
    [
        ("epd-10689", ["posthog"]),
        ("Epd 10689", ["posthog"]),
        ("posthog-inbox", ["posthog"]),
        ("jm-fe4b", ["posthog"]),
        ("mutiny-frontend diarization", ["diarize"]),
        ("#15329", ["diarize"]),
        ("15329", ["diarize"]),
        ("diarizaton", ["diarize"]),
        ("recal straem", ["diarize"]),
        ("office", ["office"]),
        ("office posthog", []),
        ("1532", ["diarize"]),
        ("1533", []),
    ],
)
def test_search(query: str, expected: list[str]) -> None:
    assert _ids(t3.search(_search_set(), query)) == expected


def test_empty_query_keeps_recency_order() -> None:
    rows = _search_set()
    assert t3.search(rows, "  ") == rows


def test_search_ranks_exact_matches_above_fuzzy_ones() -> None:
    rows = _rows(
        _thread(id="fuzzy", title="Graph overview notes", updatedAt=_iso(1)),
        _thread(id="exact", title="Gong sync", updatedAt=_iso(500)),
    )
    assert _ids(t3.search(rows, "gong"))[0] == "exact"


def test_subtitle_and_age() -> None:
    (row,) = _rows(_thread(pullRequests=[{"number": 15601}, {"number": 15600}]))
    assert t3.subtitle(row, NOW) == (
        "MutinyHQ/mutiny-frontend · jm/epd-10689-fix-posthog-inbox-report (jm-fe4b5759)"
        " · Mutiny · #15601 +1 · 1h"
    )
    (running,) = _rows(
        _thread(status="running", worktreePath=None, branch="main", updatedAt=_iso(5))
    )
    assert t3.subtitle(running, NOW).endswith("main · Mutiny · Working now")
    assert t3.relative_age(_iso(3 * 86400), NOW) == "3d"


def test_repo_labels_keep_the_owner_only_when_names_collide() -> None:
    rows = [
        {"repo": "MutinyHQ/mutiny-frontend"},
        {"repo": "joshm1/dotfiles"},
        {"repo": "other/dotfiles"},
        {"repo": ""},
    ]
    assert t3.repo_labels(rows) == {
        "MutinyHQ/mutiny-frontend": "mutiny-frontend",
        "joshm1/dotfiles": "joshm1/dotfiles",
        "other/dotfiles": "other/dotfiles",
    }
    (row,) = _rows(_thread())
    labels = t3.repo_labels([row])
    assert t3.subtitle(row, NOW, labels).startswith("mutiny-frontend · ")


def test_thread_item_links() -> None:
    (row,) = _rows(_thread(id="mcp:launch:abc"))
    item = t3.thread_item(row, NOW, "t3code")
    assert item["arg"] == "t3code://threads/env-local/mcp%3Alaunch%3Aabc"
    web = "https://app.t3.codes/threads/env-local/mcp%3Alaunch%3Aabc"
    assert item["mods"]["cmd"]["arg"] == web
    assert item["variables"] == {"web_url": web}
    assert item["uid"] == "env-local/mcp:launch:abc"
    assert item["icon"] == {"path": "icons/idle.png"}


def test_ctrl_hands_the_local_worktree_to_a_configured_workflow() -> None:
    (row,) = _rows(_thread())
    row["local"] = True
    assert "ctrl" not in t3.thread_item(row, NOW, "t3code")["mods"]
    assert t3.handoff_config({"ctrl_workflow": "com.example.flow"}) is None

    handoff = t3.handoff_config(
        {"ctrl_workflow": "com.example.flow", "ctrl_trigger": "open", "ctrl_label": "Run tools"}
    )
    ctrl = t3.thread_item(row, NOW, "t3code", handoff=handoff)["mods"]["ctrl"]
    assert ctrl == {"arg": row["worktreePath"], "subtitle": "Run tools: jm-fe4b5759"}

    row["local"] = False
    remote = t3.thread_item(row, NOW, "t3code", handoff=handoff)["mods"]["ctrl"]
    assert remote["valid"] is False


def test_render_reports_failed_environments_and_reruns_while_busy() -> None:
    cache = {
        "threads": _search_set(),
        "environments": [{"label": "Office", "error": "office unreachable"}],
    }
    output = t3.render(cache, "", NOW, busy=True, scheme="t3code")
    assert output["rerun"] == t3.RERUN_SECONDS
    assert output["skipknowledge"] is True
    last = output["items"][-1]
    assert (last["title"], last["valid"]) == ("Office: couldn't load threads", False)
    assert "rerun" not in t3.render(cache, "", NOW, busy=False, scheme="t3code")
    loading = t3.render(None, "", NOW, busy=True, scheme="t3code")["items"]
    assert loading[0]["valid"] is False


class _Tokens:
    def __init__(self) -> None:
        self.calls: list[tuple[str, bool]] = []

    def bearer(self, env_id: str, host: str | None, renew: bool = False) -> str:
        self.calls.append(("bearer", renew))
        if host == "unreachable.example":
            raise t3.SshUnavailable("ssh failed")
        return "renewed" if renew else "stale"

    def mcp(self, origin: str, renew: bool = False) -> str:
        self.calls.append(("mcp", renew))
        return "mcp-token"


def test_fetch_environment_renews_a_refused_token(monkeypatch: pytest.MonkeyPatch) -> None:
    def snapshot(origin: str, token: str) -> dict[str, Any]:
        if token == "stale":
            raise t3.Unauthorized(origin)
        return {"threads": [], "projects": [], "token": token}

    monkeypatch.setattr(t3, "fetch_snapshot", snapshot)
    tokens = _Tokens()
    env = {"id": "local", "origin": "http://127.0.0.1:3773", "host": "127.0.0.1"}
    backoff = t3.SshBackoff(Path("/nonexistent/backoff.json"), NOW)
    result = t3.fetch_environment(env, tokens, backoff, "http://127.0.0.1:3773")
    assert result["token"] == "renewed"
    assert tokens.calls == [("bearer", False), ("bearer", True)]


def test_fetch_environment_falls_back_to_mcp_without_ssh(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        t3,
        "fetch_over_mcp",
        lambda origin, token, env_id: {"via": "mcp", "env": env_id, "token": token},
    )
    tokens = _Tokens()
    env = {"id": "remote", "origin": "https://unreachable.example", "host": "unreachable.example"}
    backoff = t3.SshBackoff(tmp_path / "backoff.json", NOW)
    result = t3.fetch_environment(env, tokens, backoff, "http://127.0.0.1:3773")
    assert result == {"via": "mcp", "env": "remote", "token": "mcp-token"}
    assert json.loads((tmp_path / "backoff.json").read_text()) == {"unreachable.example": NOW}

    tokens.calls.clear()
    t3.fetch_environment(env, tokens, t3.SshBackoff(tmp_path / "backoff.json", NOW + 60), "x")
    assert tokens.calls == [("mcp", False)]


def test_token_freshness() -> None:
    assert not t3.token_fresh(None, NOW)
    assert t3.token_fresh({"token": "a", "expiresAt": _iso(-30 * 86400)}, NOW)
    assert not t3.token_fresh({"token": "a", "expiresAt": _iso(-86400)}, NOW)


def test_refresh_lock_is_exclusive(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("alfred_workflow_cache", str(tmp_path))
    with t3.refresh_lock() as first:
        assert first and t3.refreshing()
        with t3.refresh_lock() as second:
            assert not second
    assert not t3.refreshing()


def test_build_packages_an_installable_workflow(tmp_path: Path) -> None:
    target, version = build_alfred_workflow.build(WORKFLOW, tmp_path)
    workflow = setup_launcher.read_package(target)
    assert workflow == setup_launcher.Workflow("com.joshm1.t3-threads", version, "T3 Threads")
    with zipfile.ZipFile(target) as archive:
        names = set(archive.namelist())
        info = plistlib.loads(archive.read("info.plist"))
        icon = archive.read("icons/running.png")
    assert {"t3_threads.py", "icon.png", "icons/idle.png", "icons/failed.png"} <= names
    assert not any("__pycache__" in name for name in names)
    assert icon.startswith(b"\x89PNG\r\n\x1a\n")
    assert info["objects"][0]["config"]["keyword"] == "t3"
    ctrl = [c for c in info["connections"][info["objects"][0]["uid"]] if c["modifiers"] == 262144]
    assert len(ctrl) == 1
    variables = {field["variable"] for field in info["userconfigurationconfig"]}
    assert {"ctrl_workflow", "ctrl_trigger", "ctrl_label"} <= variables
    assert build_alfred_workflow.build(WORKFLOW, tmp_path / "again")[1] == version


def test_refresh_keeps_reachable_environments(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("alfred_workflow_cache", str(tmp_path))
    local = {"id": "env-local", "label": "Mutiny", "origin": "http://local", "host": None}
    office = {"id": "env-office", "label": "Office", "origin": "https://office", "host": "office"}
    monkeypatch.setattr(t3, "local_environment", lambda: local)
    monkeypatch.setattr(t3, "linked_environments", lambda: [office])

    def fetch(env: dict[str, Any], *_: Any) -> dict[str, Any]:
        if env is office:
            raise t3.FetchError("office unreachable")
        return {"threads": [_thread(id="here")], "projects": PROJECTS}

    monkeypatch.setattr(t3, "fetch_environment", fetch)
    result = t3.refresh(NOW)
    assert [row["threadId"] for row in result["threads"]] == ["here"]
    assert result["threads"][0]["local"] is True
    assert result["environments"] == [
        {"id": "env-local", "label": "Mutiny", "error": None},
        {"id": "env-office", "label": "Office", "error": "office unreachable"},
    ]
    assert json.loads((tmp_path / "threads.json").read_text()) == result


def test_build_from_a_source_folder(tmp_path: Path) -> None:
    out = tmp_path / "out"
    assert build_alfred_workflow.main(["--source", str(WORKFLOW), "--out", str(out)]) == 0
    assert (out / "T3_Threads.alfredworkflow").is_file()
    assert build_alfred_workflow.main(["--source", str(tmp_path), "--out", str(out)]) == 1
