from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path

import pytest

from dotfiles_scripts import private_repo_update
from dotfiles_scripts.private_repo_update import ResolveError, update


@pytest.fixture(autouse=True)
def isolated_git(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    config = tmp_path / "gitconfig"
    config.write_text(
        "[user]\n\tname = Test\n\temail = test@example.com\n[init]\n\tdefaultBranch = main\n"
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True)
    return result.stdout.strip()


def commit(repo: Path, name: str, text: str, message: str) -> None:
    (repo / name).write_text(text)
    git(repo, "add", name)
    git(repo, "commit", "-q", "-m", message)


class Repos:
    def __init__(self, root: Path) -> None:
        self.origin = root / "origin.git"
        self.local = root / "local"
        self.other = root / "other"
        self.work = root / "work"
        git(root, "init", "-q", "--bare", str(self.origin))
        git(root, "clone", "-q", str(self.origin), str(self.local))
        commit(self.local, "a.txt", "one\n", "seed")
        git(self.local, "push", "-q", "-u", "origin", "main")
        git(root, "clone", "-q", str(self.origin), str(self.other))

    def push_upstream(self, name: str, text: str, message: str = "upstream change") -> None:
        commit(self.other, name, text, message)
        git(self.other, "push", "-q")
        git(self.local, "fetch", "-q")

    def head(self) -> str:
        return git(self.local, "rev-parse", "HEAD")

    def upstream(self) -> str:
        return git(self.local, "rev-parse", "@{u}")


@pytest.fixture
def repos(tmp_path: Path) -> Repos:
    return Repos(tmp_path)


def no_resolver(worktree: Path, files: Sequence[str]) -> str:
    raise AssertionError(f"resolver called for {files} in {worktree}")


def writes(content: str, *extra: str):  # noqa: ANN201 - test helper factory
    calls: list[list[str]] = []

    def resolve(worktree: Path, files: Sequence[str]) -> str:
        calls.append(list(files))
        for name in files:
            (worktree / name).write_text(content)
        for name in extra:
            (worktree / name).write_text("stray\n")
        return "fake"

    resolve.calls = calls  # type: ignore[attr-defined]
    return resolve


def test_current_when_not_behind(repos: Repos) -> None:
    assert update(repos.local, repos.work, no_resolver).status == "current"


def test_fast_forwards_when_only_behind(repos: Repos) -> None:
    repos.push_upstream("b.txt", "two\n")

    outcome = update(repos.local, repos.work, no_resolver)

    assert outcome.status == "fast-forwarded"
    assert repos.head() == repos.upstream()


def test_fast_forward_keeps_unrelated_uncommitted_edits(repos: Repos) -> None:
    (repos.local / "a.txt").write_text("mine\n")
    (repos.local / "scratch.txt").write_text("untracked\n")
    repos.push_upstream("b.txt", "two\n")

    assert update(repos.local, repos.work, no_resolver).status == "fast-forwarded"

    assert (repos.local / "a.txt").read_text() == "mine\n"
    assert (repos.local / "scratch.txt").read_text() == "untracked\n"


def test_fast_forward_refused_when_uncommitted_edits_overlap(repos: Repos) -> None:
    before = repos.head()
    (repos.local / "a.txt").write_text("mine\n")
    repos.push_upstream("a.txt", "theirs\n")

    outcome = update(repos.local, repos.work, no_resolver)

    assert outcome.status == "failed"
    assert "a.txt" in outcome.detail
    assert repos.head() == before
    assert (repos.local / "a.txt").read_text() == "mine\n"


def test_skips_when_changes_are_staged(repos: Repos) -> None:
    before = repos.head()
    (repos.local / "a.txt").write_text("staged\n")
    git(repos.local, "add", "a.txt")
    repos.push_upstream("b.txt", "two\n")

    outcome = update(repos.local, repos.work, no_resolver)

    assert outcome.status == "skipped"
    assert repos.head() == before


def test_rebases_local_commits_onto_origin(repos: Repos) -> None:
    commit(repos.local, "c.txt", "local\n", "local change")
    (repos.local / "scratch.txt").write_text("untracked\n")
    repos.push_upstream("b.txt", "two\n")

    outcome = update(repos.local, repos.work, no_resolver)

    assert outcome.status == "rebased"
    assert outcome.resolver is None
    git(repos.local, "merge-base", "--is-ancestor", repos.upstream(), "HEAD")
    assert git(repos.local, "log", "-1", "--format=%s") == "local change"
    assert (repos.local / "scratch.txt").read_text() == "untracked\n"
    assert list(repos.work.iterdir()) == []


def test_resolver_settles_conflicts_and_the_result_lands(repos: Repos) -> None:
    commit(repos.local, "a.txt", "local\n", "local change")
    repos.push_upstream("a.txt", "origin\n")
    resolve = writes("merged\n")

    outcome = update(repos.local, repos.work, resolve)

    assert outcome.status == "rebased"
    assert outcome.resolver == "fake"
    assert outcome.resolved == ("a.txt",)
    assert resolve.calls == [["a.txt"]]  # type: ignore[attr-defined]
    assert (repos.local / "a.txt").read_text() == "merged\n"
    git(repos.local, "merge-base", "--is-ancestor", repos.upstream(), "HEAD")
    assert git(repos.local, "status", "--porcelain") == ""
    assert list(repos.work.iterdir()) == []


def test_abandons_the_update_when_markers_remain(repos: Repos) -> None:
    commit(repos.local, "a.txt", "local\n", "local change")
    repos.push_upstream("a.txt", "origin\n")
    before = repos.head()

    outcome = update(repos.local, repos.work, lambda worktree, files: "lazy")

    assert outcome.status == "failed"
    assert "lazy left conflicts in a.txt" in outcome.detail
    assert repos.head() == before
    assert list(repos.work.iterdir()) == []
    assert git(repos.local, "worktree", "list").count("\n") == 0


def test_abandons_the_update_when_the_resolver_fails(repos: Repos) -> None:
    commit(repos.local, "a.txt", "local\n", "local change")
    repos.push_upstream("a.txt", "origin\n")
    before = repos.head()

    def broken(worktree: Path, files: Sequence[str]) -> str:
        raise ResolveError("no agent available")

    outcome = update(repos.local, repos.work, broken)

    assert outcome.status == "failed"
    assert "no agent available" in outcome.detail
    assert repos.head() == before


def test_abandons_the_update_when_the_resolver_edits_other_files(repos: Repos) -> None:
    commit(repos.local, "a.txt", "local\n", "local change")
    repos.push_upstream("a.txt", "origin\n")
    before = repos.head()

    outcome = update(repos.local, repos.work, writes("merged\n", "seed-extra.txt"))

    assert outcome.status == "failed"
    assert "seed-extra.txt" in outcome.detail
    assert repos.head() == before


def test_keeps_the_rebased_result_when_uncommitted_edits_overlap(repos: Repos) -> None:
    commit(repos.local, "c.txt", "local\n", "local change")
    commit(repos.other, "a.txt", "origin\n", "upstream edits a")
    git(repos.other, "push", "-q")
    git(repos.local, "fetch", "-q")
    (repos.local / "a.txt").write_text("mine\n")
    before = repos.head()

    outcome = update(repos.local, repos.work, no_resolver)

    assert outcome.status == "failed"
    assert repos.head() == before
    assert (repos.local / "a.txt").read_text() == "mine\n"
    kept = git(repos.local, "rev-parse", "refs/dotfiles-auto-update/main")
    git(repos.local, "merge-base", "--is-ancestor", repos.upstream(), kept)
    assert "refs/dotfiles-auto-update/main" in outcome.detail


def test_leaves_a_file_deleted_on_one_side_to_a_person(repos: Repos) -> None:
    commit(repos.local, "a.txt", "local\n", "local change")
    git(repos.other, "rm", "-q", "a.txt")
    git(repos.other, "commit", "-q", "-m", "drop a")
    git(repos.other, "push", "-q")
    git(repos.local, "fetch", "-q")
    before = repos.head()

    outcome = update(repos.local, repos.work, no_resolver)

    assert outcome.status == "failed"
    assert "deleted" in outcome.detail
    assert repos.head() == before


def test_agent_prompt_names_the_files() -> None:
    prompt = private_repo_update._prompt(["a.txt", "b/c.md"])  # pyright: ignore[reportPrivateUsage]
    assert "a.txt, b/c.md" in prompt


def test_scheduled_check_rebases_and_reports_the_resolution(
    repos: Repos, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dotfiles_scripts import check_private_repo as check

    cache = tmp_path / "cache"
    monkeypatch.setattr(check, "PRIVATE_DOTFILES", repos.local)
    monkeypatch.setattr(check, "CACHE_DIR", cache)
    monkeypatch.setattr(check, "STATE_FILE", cache / "state.json")
    monkeypatch.setattr(check, "LOG_FILE", cache / "check-repo.log")
    monkeypatch.setattr(check, "UPDATE_DIR", cache / "auto-update")
    monkeypatch.setattr(check, "UPDATE_LOCK", cache / "auto-update.lock")
    monkeypatch.setattr(check, "_resolve", writes("merged\n"))
    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(check, "_notify", lambda title, message: sent.append((title, message)))
    commit(repos.local, "a.txt", "local\n", "local change")
    commit(repos.other, "a.txt", "origin\n", "upstream change")
    git(repos.other, "push", "-q")

    check._do_check(force=False, update=True)  # pyright: ignore[reportPrivateUsage]

    assert (repos.local / "a.txt").read_text() == "merged\n"
    assert len(sent) == 1
    title, message = sent[0]
    assert title == "dotfiles-private out of sync"
    assert "fake resolved conflicts in a.txt" in message
    assert "1 commit ahead of origin" in message
