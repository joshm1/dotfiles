import subprocess
from pathlib import Path

import pytest

from dotfiles_scripts import setup_homebrew


@pytest.fixture
def brew(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, list[list[str]]]:
    repo = tmp_path / "dotfiles"
    (repo / "homebrew").mkdir(parents=True)
    brewfile = repo / "homebrew" / "Brewfile"
    brewfile.write_text("brew 'jq'\n", encoding="utf-8")
    calls: list[list[str]] = []

    def run_cmd(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0)

    monkeypatch.setattr(setup_homebrew, "DOTFILES_REPO", repo)
    monkeypatch.setattr(setup_homebrew, "get_brewfiles", lambda: [brewfile])

    def create_symlink(source: Path, target: Path) -> bool:
        return True

    monkeypatch.setattr(setup_homebrew, "create_symlink", create_symlink)
    monkeypatch.setattr(setup_homebrew, "run_cmd", run_cmd)
    return brewfile, calls


def test_brew_bundle_runs_again_only_when_a_brewfile_changes(
    brew: tuple[Path, list[list[str]]],
) -> None:
    brewfile, calls = brew

    setup_homebrew.run_brew_bundle()
    setup_homebrew.run_brew_bundle()
    assert len(calls) == 1

    brewfile.write_text("brew 'jq'\nbrew 'minisign'\n", encoding="utf-8")
    setup_homebrew.run_brew_bundle()
    assert len(calls) == 2


def test_brew_bundle_retries_after_a_failed_install(
    brew: tuple[Path, list[list[str]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    _, calls = brew

    def failing(cmd: list[str], **_: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        raise subprocess.CalledProcessError(1, cmd)

    monkeypatch.setattr(setup_homebrew, "run_cmd", failing)
    setup_homebrew.run_brew_bundle()
    setup_homebrew.run_brew_bundle()
    assert len(calls) == 2
