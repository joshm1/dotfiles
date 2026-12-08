#!/usr/bin/env python3
"""Check that the 1Password CLI can read secrets, and say so loudly if not.

mise configs under ~/projects read tokens through ``op-cached`` (``op read``
with a cache), and the SSH key pull reads from 1Password too. Without a
signed-in ``op`` every mise command in those folders fails, so setup flags it
before mise runs, and in a terminal waits while the person fixes it.
"""

from __future__ import annotations

import shutil
import sys

from dotfiles_scripts.op_ssh import op_has_account
from dotfiles_scripts.setup_utils import (
    is_mac,
    print_header,
    print_success,
    print_warning,
)

INTEGRATION_HINT = (
    "In the 1Password app, turn on Settings > Developer > Integrate with 1Password CLI, "
    "and keep the app unlocked (or run `op account add`)."
)


def main() -> int:
    print_header("1Password CLI")

    if shutil.which("op") is None:
        install = "brew install 1password-cli" if is_mac() else "your setup hooks"
        print_warning(
            "The 1Password CLI (op) is not installed, so secrets read through op-cached "
            f"(mise env in ~/projects) won't load. Install it ({install}), then re-run setup."
        )
        return 0

    while not op_has_account():
        print_warning(
            "The 1Password CLI has no account, so secrets read through op-cached "
            "(mise env in ~/projects) and the SSH key pull will fail."
        )
        print(f"  {INTEGRATION_HINT}")
        if not sys.stdin.isatty():
            return 0
        choice = input("  r) retry once that's done   c) continue without it  [r/c]: ")
        if choice.strip().lower() == "c":
            return 0

    print_success("1Password CLI is set up")
    return 0


if __name__ == "__main__":
    sys.exit(main())
