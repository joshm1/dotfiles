from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from dotfiles_scripts import setup_systemd_user


def test_links_every_unit_and_starts_only_the_timers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    units = tmp_path / "repo/systemd/user"
    units.mkdir(parents=True)
    for name in ("job.service", "job.timer", "README.md"):
        (units / name).write_text("")
    unit_dir = tmp_path / "home/.config/systemd/user"
    calls: list[tuple[str, ...]] = []

    def systemctl(*args: str) -> subprocess.CompletedProcess[str]:
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(setup_systemd_user, "UNITS_DIR", units)
    monkeypatch.setattr(setup_systemd_user, "USER_UNIT_DIR", unit_dir)
    monkeypatch.setattr(setup_systemd_user, "is_linux", lambda: True)
    monkeypatch.setattr(setup_systemd_user.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(setup_systemd_user, "_systemctl", systemctl)

    assert setup_systemd_user.main() == 0

    assert sorted(p.name for p in unit_dir.iterdir()) == ["job.service", "job.timer"]
    assert (unit_dir / "job.timer").resolve() == units / "job.timer"
    assert calls == [("daemon-reload",), ("enable", "job.timer"), ("restart", "job.timer")]


def test_does_nothing_off_linux(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup_systemd_user, "is_linux", lambda: False)
    monkeypatch.setattr(setup_systemd_user, "USER_UNIT_DIR", tmp_path / "units")

    assert setup_systemd_user.main() == 0
    assert not (tmp_path / "units").exists()
