#!/usr/bin/env python3
"""
Main setup script for dotfiles.

This script uses only the standard library so it can run with system Python (3.9+).
It orchestrates the setup of all dotfiles components.
"""

from __future__ import annotations

import os
import platform
import sys
from pathlib import Path

# Add parent directory to path so we can import sibling modules
# when running directly with system Python
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).parent.parent))

from dotfiles_scripts.setup_utils import (
    DOTFILES,
    DOTFILES_REPO,
    create_symlink,
    ensure_private_dotfiles_symlink,
    get_private_dotfiles,
    print_error,
    print_header,
    print_success,
    print_warning,
    run_cmd,
    symlink_home_dir,
)


def is_mac() -> bool:
    return platform.system() == "Darwin"


def is_wsl() -> bool:
    try:
        with Path("/proc/version").open() as f:
            return "microsoft" in f.read().lower()
    except FileNotFoundError:
        return False


def setup_git_submodules() -> bool:
    """Initialize and update git submodules."""
    print_header("Git submodules")
    try:
        run_cmd(["git", "submodule", "update", "--init"], cwd=DOTFILES_REPO)
        return True
    except Exception:
        return False


def setup_dotfiles_symlink() -> bool:
    """Create the ~/.dotfiles symlink to the repo."""
    print_header("Dotfiles symlink")
    return create_symlink(DOTFILES_REPO, DOTFILES)


def setup_config_dir() -> bool:
    """Ensure ~/.config directory exists."""
    config_dir = Path.home() / ".config"
    config_dir.mkdir(exist_ok=True)
    print_success(f"Ensured {config_dir} exists")
    return True


def symlink_home_files() -> bool:
    """Symlink all files from home/ directory to $HOME."""
    print_header("Symlinking home files")

    home_dir = DOTFILES_REPO / "home"
    if not home_dir.exists():
        print_error(f"home/ directory not found at {home_dir}")
        return False

    return symlink_home_dir(home_dir)


def run_setup_module(module_name: str) -> bool:
    """Run a setup module."""
    try:
        module = __import__(f"dotfiles_scripts.{module_name}", fromlist=["main"])
        return module.main() == 0
    except Exception as e:
        print_error(f"Failed to run {module_name}: {e}")
        return False


def cli() -> int:
    """CLI entry point."""
    print_header("Dotfiles Setup")
    print(f"Repository: {DOTFILES_REPO}")
    print(f"Target:     {DOTFILES}")
    print(f"Platform:   {'macOS' if is_mac() else 'WSL' if is_wsl() else 'Linux'}")
    print(f"Python:     {sys.version}")

    os.chdir(DOTFILES_REPO)

    # Phase 1: Basic setup (no dependencies)
    steps = [
        ("Git submodules", setup_git_submodules),
        ("Dotfiles symlink", setup_dotfiles_symlink),
        ("Config directory", setup_config_dir),
    ]

    for name, func in steps:
        if not func():
            print_error(f"Failed: {name}")
            return 1

    # Resolve the private tree before any phase reads device options.
    ensure_private_dotfiles_symlink()

    # mise's config templates run helpers from ~/bin (op-cached), which a
    # fresh shell may not have on PATH yet.
    # Some installers append ~/.local/bin to rc files
    # when it isn't on PATH, so make sure it is.
    for directory in (Path.home() / ".local" / "bin", Path.home() / "bin"):
        if str(directory) not in os.environ.get("PATH", "").split(os.pathsep):
            os.environ["PATH"] = os.pathsep.join([str(directory), os.environ.get("PATH", "")])

    # Phase 2: Device ID (needed for device-specific Homebrew casks)
    run_setup_module("setup_device_id")

    # Phase 3: macOS defaults
    run_setup_module("setup_macos")

    # Phase 4: Homebrew (uses device_id for device-specific Dropbox Brewfiles)
    if not run_setup_module("setup_homebrew"):
        print_error("Homebrew setup failed")
        return 1

    # Phase 5: Neovim nightly (install early as a core editor)
    run_setup_module("setup_neovim")

    # Shell setup
    run_setup_module("setup_zsh")

    # Neovim config
    run_setup_module("setup_vim")

    # Symlink home files
    symlink_home_files()

    # fzf
    run_setup_module("setup_fzf")

    # Before the steps that read secrets from 1Password (SSH keys, mise env).
    run_setup_module("setup_op_cli")

    # Private configuration and cloud-synced state.
    if get_private_dotfiles() is not None:
        run_setup_module("setup_dropbox")
        run_setup_module("setup_zsh_history")
        # Needs .dotfiles-private mounted (reads .dotfiles-config and writes
        # to home/.ssh/). Runs before launchd so the runtime LaunchAgent's
        # first tick sees the correct SSH identity backend.
        run_setup_module("setup_ssh_identity")
    else:
        print_warning("~/.dotfiles-private is not set up - skipping cloud-dependent setup")
        print(
            "  Mount Google Drive or Dropbox, then run setup-dropbox, "
            "setup-zsh-history, and setup-ssh-identity"
        )

    # mise reads its global tool list and the project config through the new links.
    run_setup_module("setup_mise")

    # Private per-device setup hooks. Generic extension point —
    # runs every executable in ~/.dotfiles-private/setup-hooks/ (e.g. the
    # cubic CLI installer, gated to mutiny machines). No-op if the private
    # tree or the hooks dir is absent. Runs after symlinks + homebrew so
    # hooks can rely on ~/.config/dotfiles/* and system tools being present.
    run_setup_module("setup_private_hook")

    # Private dotfiles repo (GitHub + GDrive-runtime hybrid). Prompts
    # for the one-time per-machine config when interactive; skips gracefully
    # when unconfigured, non-interactive, or gh isn't authenticated. Called
    # directly rather than via run_setup_module because its main() is a click
    # command (which would otherwise parse the orchestrator's argv).
    try:
        from dotfiles_scripts import setup_private_repo

        setup_private_repo.run_as_phase()
    except Exception as e:
        print_error(f"Failed to run setup_private_repo: {e}")

    # launchd agents (e.g. hourly detach-cloud-cache)
    run_setup_module("setup_launchd")

    # systemd user timers, the Linux counterpart (e.g. hourly check-private-repo)
    run_setup_module("setup_systemd_user")

    # Alfred workflow + BetterTouchTool hotkeys, only where the Brewfiles install them
    run_setup_module("setup_launcher")

    # Runs after setup_homebrew so codex is available for the security audit
    run_setup_module("setup_coding_tools")

    print_header("Setup Complete!")
    print("Language runtimes (Python, Node, Ruby) are managed by mise.")
    print("Run 'mise doctor' to verify your setup.")

    return 0


if __name__ == "__main__":
    sys.exit(cli())
