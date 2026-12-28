"""Bring a checkout up to date with its upstream without touching uncommitted work.

Only behind: fast-forward. Behind and ahead: replay the local commits onto the
upstream in a throwaway worktree, hand any conflicts to a resolver (a headless
coding agent in production), then move the checkout to the result with
``git reset --keep``, which refuses rather than overwrite uncommitted edits.
The checkout itself is never mid-rebase, and nothing is pushed.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Literal, Union

Status = Literal["current", "fast-forwarded", "rebased", "skipped", "failed"]

RESOLVE_TIMEOUT_SECONDS = 900
KEPT_REF_PREFIX = "refs/dotfiles-auto-update/"

_IN_PROGRESS = (
    "rebase-merge",
    "rebase-apply",
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "BISECT_LOG",
)
_MARKERS = (b"<<<<<<< ", b"||||||| ", b">>>>>>> ")


@dataclass(frozen=True)
class Outcome:
    status: Status
    detail: str = ""
    resolver: str | None = None
    resolved: tuple[str, ...] = ()


class ResolveError(Exception):
    """The resolver could not settle the conflicts."""


Resolver = Callable[[Path, Sequence[str]], str]
"""Edits the conflicted files in a worktree; returns its own name for reporting."""

Log = Callable[[str], None]


def _ignore(_line: str) -> None:
    return None


@dataclass(frozen=True)
class _Run:
    code: int
    out: str
    err: str


def _git(cwd: Path, *args: str) -> _Run:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        # Rebase steps would otherwise open an editor for commit messages.
        env={**os.environ, "GIT_EDITOR": "true"},
    )
    return _Run(result.returncode, result.stdout.strip(), result.stderr.strip())


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _git_error(run: _Run) -> str:
    """First line of a git error, with any file list git indents under it."""
    lines = [line for line in (run.err or run.out).splitlines() if line.strip()]
    if not lines:
        return f"git exited {run.code}"
    files = [line.strip() for line in lines[1:] if line.startswith(("\t", " "))]
    head = lines[0].removeprefix("error: ").removeprefix("fatal: ").rstrip(":")
    return f"{head}: {', '.join(files)}" if files else head


def _operation_in_progress(repo: Path) -> bool:
    args = [arg for name in _IN_PROGRESS for arg in ("--git-path", name)]
    paths = _git(repo, "rev-parse", *args).out.splitlines()
    return any((repo / path).exists() for path in paths)


def _has_staged_changes(repo: Path) -> bool:
    return _git(repo, "diff", "--cached", "--quiet").code != 0


def _count(repo: Path, revisions: str) -> int:
    out = _git(repo, "rev-list", "--count", revisions).out
    return int(out) if out.isdigit() else 0


def _has_markers(path: Path) -> bool:
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    # A binary conflict has no markers to remove; editing text can't settle it.
    if b"\0" in data:
        return True
    return any(line.startswith(_MARKERS) for line in data.splitlines())


def update(repo: Path, work_root: Path, resolve: Resolver, log: Log = _ignore) -> Outcome:
    """Fast-forward or rebase ``repo``'s branch onto its upstream (already fetched)."""
    branch = _git(repo, "symbolic-ref", "-q", "--short", "HEAD")
    if branch.code != 0:
        return Outcome("skipped", "HEAD is detached")
    upstream = _git(repo, "rev-parse", "--verify", "-q", "@{u}")
    if upstream.code != 0:
        return Outcome("skipped", f"{branch.out} has no upstream")
    behind = _count(repo, "HEAD..@{u}")
    if behind == 0:
        return Outcome("current")
    if _operation_in_progress(repo):
        return Outcome("skipped", "a git operation is in progress")
    if _has_staged_changes(repo):
        return Outcome("skipped", "changes are staged")

    ahead = _count(repo, "@{u}..HEAD")
    if ahead == 0:
        merged = _git(repo, "merge", "--ff-only", "--quiet", upstream.out)
        if merged.code != 0:
            return Outcome("failed", f"could not pull: {_git_error(merged)}")
        return Outcome("fast-forwarded", f"pulled {_plural(behind, 'commit')}")

    head = _git(repo, "rev-parse", "HEAD").out
    replayed = _replay_in_worktree(repo, work_root, head, upstream.out, ahead, resolve, log)
    if isinstance(replayed, Outcome):
        return replayed
    new_head, resolver, resolved = replayed
    summary = (
        f"rebased {_plural(ahead, 'local commit')} onto {_plural(behind, 'new commit')} "
        f"from origin (was {head[:8]})"
    )

    kept = f"{KEPT_REF_PREFIX}{branch.out}"
    if (
        _git(repo, "rev-parse", "HEAD").out != head
        or _operation_in_progress(repo)
        or _has_staged_changes(repo)
    ):
        _git(repo, "update-ref", kept, new_head)
        return Outcome(
            "failed",
            f"the checkout changed during the update; the rebased result is at {kept}",
            resolver,
            resolved,
        )
    moved = _git(repo, "reset", "--keep", "--quiet", new_head)
    if moved.code != 0:
        _git(repo, "update-ref", kept, new_head)
        return Outcome(
            "failed",
            f"uncommitted edits overlap the update ({_git_error(moved)}); "
            f"the rebased result is at {kept}",
            resolver,
            resolved,
        )
    _git(repo, "update-ref", "-d", kept)
    return Outcome("rebased", summary, resolver, resolved)


_Replayed = Union[Outcome, tuple[str, Union[str, None], tuple[str, ...]]]


def _replay_in_worktree(
    repo: Path,
    work_root: Path,
    head: str,
    upstream: str,
    ahead: int,
    resolve: Resolver,
    log: Log,
) -> _Replayed:
    work_root.mkdir(parents=True, exist_ok=True)
    worktree = work_root / head[:12]
    if worktree.exists():
        _git(repo, "worktree", "remove", "--force", str(worktree))
        shutil.rmtree(worktree, ignore_errors=True)
    _git(repo, "worktree", "prune")
    added = _git(repo, "worktree", "add", "--quiet", "--detach", str(worktree), head)
    if added.code != 0:
        return Outcome("failed", f"could not create a worktree: {_git_error(added)}")
    try:
        return _replay(worktree, upstream, ahead, resolve, log)
    finally:
        _git(repo, "worktree", "remove", "--force", str(worktree))
        _git(repo, "worktree", "prune")


def _abort(worktree: Path, detail: str) -> Outcome:
    _git(worktree, "rebase", "--abort")
    return Outcome("failed", detail)


def _rebasing(worktree: Path) -> bool:
    return _operation_in_progress(worktree)


def _one_side_deleted(worktree: Path, files: Sequence[str]) -> list[str]:
    """Conflicted paths missing from one side: keeping or dropping them is a person's call."""
    stages: dict[str, set[str]] = {}
    for line in _git(worktree, "ls-files", "-u").out.splitlines():
        info, _, path = line.partition("\t")
        stages.setdefault(path, set()).add(info.split()[-1])
    return [name for name in files if not {"2", "3"} <= stages.get(name, set())]


def _stray_edits(worktree: Path, conflicted: Sequence[str]) -> list[str]:
    changed = set(_git(worktree, "diff", "--name-only").out.splitlines())
    untracked = set(_git(worktree, "ls-files", "--others", "--exclude-standard").out.splitlines())
    return sorted((changed | untracked) - set(conflicted))


def _replay(worktree: Path, upstream: str, ahead: int, resolve: Resolver, log: Log) -> _Replayed:
    # rebase.updateRefs in someone's config would move other branches too.
    step = _git(worktree, "rebase", "--no-update-refs", upstream)
    resolver: str | None = None
    resolved: list[str] = []
    stops = 0
    while _rebasing(worktree):
        stops += 1
        if stops > ahead + 1:
            return _abort(worktree, "the rebase kept stopping; abandoned it")
        conflicted = _git(worktree, "diff", "--name-only", "--diff-filter=U").out.splitlines()
        if not conflicted:
            # Settled with nothing left to commit: the change is already upstream.
            if not _has_staged_changes(worktree):
                step = _git(worktree, "rebase", "--skip")
                continue
            return _abort(worktree, f"the rebase stopped: {_git_error(step)}")

        deleted = _one_side_deleted(worktree, conflicted)
        if deleted:
            return _abort(
                worktree, f"deleted on one side, changed on the other: {', '.join(deleted)}"
            )
        # rerere may already have replayed a recorded resolution.
        pending = [name for name in conflicted if _has_markers(worktree / name)]
        if pending:
            log(f"resolving conflicts in {', '.join(pending)}")
            try:
                resolver = resolve(worktree, pending)
            except ResolveError as e:
                return _abort(worktree, f"could not resolve conflicts in {', '.join(pending)}: {e}")
            left = [name for name in pending if _has_markers(worktree / name)]
            if left:
                return _abort(worktree, f"{resolver} left conflicts in {', '.join(left)}")
            stray = _stray_edits(worktree, conflicted)
            if stray:
                return _abort(
                    worktree, f"{resolver} edited files outside the conflict: {', '.join(stray)}"
                )
            resolved.extend(name for name in pending if name not in resolved)
        _git(worktree, "add", "--", *conflicted)
        step = _git(worktree, "rebase", "--continue")

    if step.code != 0:
        return Outcome("failed", f"the rebase failed: {_git_error(step)}")
    return _git(worktree, "rev-parse", "HEAD").out, resolver, tuple(resolved)


_PROMPT = """\
`git rebase` stopped on conflicts in this checkout of a private dotfiles repository. It is \
replaying this machine's unpushed commit (REBASE_HEAD) on top of newer commits from origin.

Resolve the conflicts in: {files}

In each conflict block, the part between `<<<<<<<` and `|||||||` or `=======` is origin's side \
(plus any local commits already replayed), the part between `=======` and `>>>>>>>` is the \
commit being replayed, and a `|||||||` part, when present, is the common ancestor. Keep what \
each side meant: usually both changes, adapted to each other. To see what each side intended, \
use plain git, such as `git show REBASE_HEAD` or `git log -p -3 HEAD -- <file>`.

Rules:
- Edit only the files listed above, and remove every conflict marker from them.
- Do not stage, commit, or run any git command that changes state: the caller does that.
- If you cannot tell how to combine a conflict, leave its markers in place. The caller then \
abandons the update and leaves it to the owner.

Finish with one line per file saying how you resolved it.
"""


def _prompt(files: Sequence[str]) -> str:
    return _PROMPT.format(files=", ".join(files))


def _find(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    # launchd and systemd jobs can run with a PATH that lacks ~/.local/bin.
    local = Path.home() / ".local" / "bin" / name
    return str(local) if local.is_file() else None


def _agent_commands(worktree: Path) -> list[tuple[str, list[str]]]:
    commands: list[tuple[str, list[str]]] = []
    claude = _find("claude")
    if claude:
        commands.append(
            (
                "claude",
                [
                    claude,
                    "-p",
                    "--permission-mode",
                    "acceptEdits",
                    "--tools",
                    "Read,Edit,Write,Glob,Grep,Bash",
                    "--allowedTools",
                    "Bash(git log:*),Bash(git show:*),Bash(git diff:*),Bash(git status:*)",
                    # User settings carry hooks (notifications, session trackers)
                    # meant for interactive sessions.
                    "--setting-sources",
                    "project",
                    "--strict-mcp-config",
                    "--no-session-persistence",
                ],
            )
        )
    codex = _find("codex")
    if codex:
        commands.append(
            (
                "codex",
                [
                    codex,
                    "exec",
                    "--sandbox",
                    "workspace-write",
                    "--ephemeral",
                    "--skip-git-repo-check",
                    "-C",
                    str(worktree),
                    "-",
                ],
            )
        )
    return commands


def resolve_with_agent(worktree: Path, files: Sequence[str], log: Log = _ignore) -> str:
    """Resolve conflicts headlessly with claude, or codex when claude is missing or fails."""
    commands = _agent_commands(worktree)
    if not commands:
        raise ResolveError("neither claude nor codex is installed")
    errors: list[str] = []
    for name, argv in commands:
        try:
            result = subprocess.run(
                argv,
                cwd=worktree,
                input=_prompt(files),
                capture_output=True,
                text=True,
                timeout=RESOLVE_TIMEOUT_SECONDS,
                check=False,
            )
        except subprocess.TimeoutExpired:
            errors.append(f"{name} timed out after {RESOLVE_TIMEOUT_SECONDS}s")
            continue
        except OSError as e:
            errors.append(f"{name} could not start: {e}")
            continue
        if result.returncode == 0:
            for line in result.stdout.strip().splitlines()[-20:]:
                log(f"{name}: {line}")
            return name
        output = (result.stderr or result.stdout).strip().splitlines()
        errors.append(f"{name} exited {result.returncode}: {output[-1] if output else ''}")
    raise ResolveError("; ".join(errors))
