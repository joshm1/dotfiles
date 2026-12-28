#!/usr/bin/env python3
"""Install and start the systemd user timers this repo ships (Linux only).

The Linux counterpart of ``setup_launchd``: each unit in ``systemd/user/`` is
linked into ``~/.config/systemd/user/``, the user manager is reloaded so edits
take effect, and every timer is enabled and restarted. Kept out of ``home/`` so
Macs never get the unit files.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

from dotfiles_scripts.setup_utils import (
    DOTFILES_REPO,
    create_symlink,
    is_linux,
    print_header,
    print_step,
    print_success,
    print_warning,
)

UNITS_DIR = DOTFILES_REPO / "systemd" / "user"
USER_UNIT_DIR = Path.home() / ".config" / "systemd" / "user"


def _systemctl(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["systemctl", "--user", *args], check=False, capture_output=True, text=True
    )


def main() -> int:
    print_header("systemd user timers")
    if not is_linux():
        print_step("Not Linux — skipping systemd user timers")
        return 0
    if not shutil.which("systemctl"):
        print_step("systemctl not found — skipping systemd user timers")
        return 0
    units = sorted(p for p in UNITS_DIR.glob("*") if p.suffix in (".service", ".timer"))
    if not units:
        print_step(f"No units in {UNITS_DIR}")
        return 0

    USER_UNIT_DIR.mkdir(parents=True, exist_ok=True)
    ok = all([create_symlink(unit, USER_UNIT_DIR / unit.name) for unit in units])

    reload = _systemctl("daemon-reload")
    if reload.returncode != 0:
        # No user manager (e.g. a container or WSL without systemd).
        print_warning(f"systemctl --user daemon-reload failed: {reload.stderr.strip()}")
        return 0

    for timer in (unit.name for unit in units if unit.suffix == ".timer"):
        enabled = _systemctl("enable", timer)
        started = _systemctl("restart", timer)
        if enabled.returncode != 0 or started.returncode != 0:
            error = (enabled.stderr or started.stderr).strip()
            print_warning(f"could not start {timer}: {error}")
            ok = False
        else:
            print_success(f"started {timer}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
