#!/usr/bin/env python3
"""Install Claude Code companion tools: git-ai and enabled plugins."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path
from typing import cast

from dotfiles_scripts.setup_utils import (
    DOTFILES_REPO,
    PRIVATE_DOTFILES,
    is_mac,
    print_header,
    print_step,
    print_success,
    print_warning,
)

_CLAUDE_INSTALLER = "https://claude.ai/install.sh"
_GIT_AI_INSTALL = "https://usegitai.com/install.sh"

# settings.json (device-specific symlink) declares which plugins are enabled;
# its `enabledPlugins` keys are `plugin@marketplace` ids. The enable toggle
# syncs via dotfiles, but the actual install is per-machine runtime state — this
# is what closes that gap on a fresh box.
_CLAUDE_SETTINGS = Path.home() / ".claude" / "settings.json"

# marketplace name -> source accepted by `claude plugin marketplace add`
# (a GitHub `owner/repo` or an absolute local path). Only consulted when the
# marketplace isn't already configured on this machine. settings.json names the
# marketplace but not its origin, so keep this in sync when adding a new one.
_MARKETPLACE_SOURCES = {
    "claude-plugins-official": "anthropics/claude-plugins-official",
    "openai-codex": "openai/codex-plugin-cc",
    "superpowers-dev": "obra/superpowers",
    "chrome-devtools-plugins": "ChromeDevTools/chrome-devtools-mcp",
    "dev-browser-marketplace": "sawyerhood/dev-browser",
    "claude-code-workflows": "wshobson/agents",
    "joshm1-claude-plugins": str(Path.home() / "projects" / "joshm1" / "joshm1-claude-plugins"),
    "skills-private": str(Path.home() / "projects" / "joshm1" / "skills-private"),
}


_GIT_AI_RC_MARKER = "# Added by git-ai installer"


def _strip_git_ai_rc_lines() -> None:
    """Drop the PATH block git-ai's installer appends to shell rc files.

    It writes this machine's absolute home path (``/home/...`` or
    ``/Users/...``) even when a ``$HOME`` line is already there, and the rc
    files are links into the dotfiles repos, so the line would reach every
    other machine. ``home/.zshrc`` carries a portable line instead.
    """
    repos = (DOTFILES_REPO.resolve(), PRIVATE_DOTFILES.resolve())
    for name in (".zshrc", ".bashrc", ".bash_profile", ".profile"):
        rc = (Path.home() / name).resolve()
        if not rc.is_file() or not any(rc.is_relative_to(repo) for repo in repos):
            continue
        lines = rc.read_text().splitlines(keepends=True)
        kept: list[str] = []
        skip_next = False
        for line in lines:
            if skip_next:
                skip_next = False
                if ".git-ai/bin" in line:
                    continue
            if line.startswith(_GIT_AI_RC_MARKER):
                skip_next = True
                if kept and not kept[-1].strip():
                    kept.pop()
                continue
            kept.append(line)
        if kept != lines:
            rc.write_text("".join(kept))
            print_step(f"Removed git-ai's machine-specific PATH line from {rc}")


def setup_git_ai() -> bool:
    git_ai = Path.home() / ".git-ai" / "bin" / "git-ai"
    if git_ai.exists():
        print_success("git-ai already installed")
        return True

    print_step("Installing git-ai...")
    try:
        req = urllib.request.Request(_GIT_AI_INSTALL, headers={"User-Agent": "curl/8.0"})
        script = urllib.request.urlopen(req).read()
        subprocess.run(["bash"], input=script, check=True)
        _strip_git_ai_rc_lines()
        print_success("git-ai installed")
        return True
    except Exception as e:
        print_warning(f"git-ai install failed: {e}")
        print(f"  Manual install: curl -fsSL {_GIT_AI_INSTALL} | bash")
        return False


def setup_claude() -> bool:
    if shutil.which("claude"):
        print_success("Claude Code already installed")
        return True

    print_step("Installing Claude Code...")
    try:
        with urllib.request.urlopen(_CLAUDE_INSTALLER) as response:
            subprocess.run(["/bin/bash"], input=response.read(), check=True)
    except (OSError, subprocess.CalledProcessError) as e:
        print_warning(f"Claude Code install failed: {e}")
        return False
    return True


def _enabled_plugin_ids() -> list[str]:
    """Read `plugin@marketplace` ids that settings.json marks enabled."""
    try:
        data = json.loads(_CLAUDE_SETTINGS.read_text())
    except FileNotFoundError:
        print_warning(f"{_CLAUDE_SETTINGS} not found — skipping plugin install")
        return []
    except (OSError, json.JSONDecodeError) as e:
        print_warning(f"could not read {_CLAUDE_SETTINGS}: {e}")
        return []
    return sorted(pid for pid, on in data.get("enabledPlugins", {}).items() if on)


def _claude_json(*args: str) -> list[dict[str, object]] | None:
    """Run a `claude ... --json` command and parse its array output, or None."""
    try:
        out = subprocess.run(
            ["claude", *args, "--json"], capture_output=True, text=True, check=True
        ).stdout
        parsed: object = json.loads(out)
    except (subprocess.CalledProcessError, json.JSONDecodeError):
        return None
    if not isinstance(parsed, list):
        return None
    items = cast("list[object]", parsed)
    return [cast("dict[str, object]", item) for item in items if isinstance(item, dict)]


def setup_claude_plugins() -> bool:
    """Install the plugins settings.json declares enabled (idempotent).

    The enable toggle travels with dotfiles, but each machine must install the
    plugins itself. Derives the needed marketplaces from the enabled ids, adds
    any that are missing, then installs whatever isn't already present.
    """
    if not shutil.which("claude"):
        print_warning("claude not in PATH — skipping plugin install")
        return False

    enabled = _enabled_plugin_ids()
    if not enabled:
        return True

    print_step(f"Ensuring {len(enabled)} enabled Claude Code plugins are installed...")

    # Configure every marketplace the enabled plugins reference.
    configured = {
        name
        for marketplace in (_claude_json("plugin", "marketplace", "list") or [])
        if isinstance(name := marketplace.get("name"), str)
    }
    needed = {pid.split("@", 1)[1] for pid in enabled if "@" in pid}
    for mp in sorted(needed - configured):
        source = _MARKETPLACE_SOURCES.get(mp)
        if not source:
            print_warning(
                f"unknown marketplace '{mp}' — add it manually; its plugins will be skipped"
            )
            continue
        if Path(source).is_absolute() and not Path(source).exists():
            print_warning(f"marketplace '{mp}' source path missing: {source} — skipping")
            continue
        print_step(f"Adding marketplace {mp} ({source})...")
        try:
            subprocess.run(["claude", "plugin", "marketplace", "add", source], check=True)
            configured.add(mp)
        except subprocess.CalledProcessError as e:
            print_warning(f"failed to add marketplace {mp}: {e}")

    # Install each enabled plugin that isn't already installed.
    installed = {
        plugin_id
        for plugin in (_claude_json("plugin", "list") or [])
        if isinstance(plugin_id := plugin.get("id"), str)
    }
    ok = True
    for pid in enabled:
        if pid in installed:
            continue
        mp = pid.split("@", 1)[1] if "@" in pid else ""
        if mp and mp not in configured:
            print_warning(f"skipping {pid}: marketplace '{mp}' not configured")
            ok = False
            continue
        print_step(f"Installing {pid}...")
        try:
            subprocess.run(["claude", "plugin", "install", pid], check=True)
        except subprocess.CalledProcessError as e:
            print_warning(f"failed to install {pid}: {e}")
            ok = False

    print_success("Claude Code plugins ready (restart Claude Code to load them)")
    return ok


def main() -> int:
    print_header("Setting up Claude Code companion tools")
    ok = setup_claude() if is_mac() else True
    ok = setup_git_ai() and ok
    ok = setup_claude_plugins() and ok
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
