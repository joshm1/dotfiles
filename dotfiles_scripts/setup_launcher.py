#!/usr/bin/env python3
"""Configure Alfred and BetterTouchTool on devices whose Brewfiles install them.

Alfred: installs every ``.alfredworkflow`` kept in Google Drive under
``Apps/Alfred/Workflows`` straight into Alfred's preferences, then asks Alfred to
reload it. A workflow is only reinstalled when it isn't installed yet or its version
differs from the installed copy, so bump a workflow's version in Alfred before
exporting it back to Drive.

BetterTouchTool: adds the global window-management hotkeys that are missing.
"""

from __future__ import annotations

import json
import plistlib
import shutil
import subprocess
import sys
import time
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from dotfiles_scripts.setup_homebrew import configured_casks
from dotfiles_scripts.setup_utils import (
    gdrive_candidates,
    is_mac,
    print_header,
    print_step,
    print_success,
    print_warning,
)

ALFRED_CASK = "alfred"
ALFRED_BUNDLE_ID = "com.runningwithcrayons.Alfred"
BTT_CASK = "bettertouchtool"
BTT_APP = Path("/Applications/BetterTouchTool.app")
WORKFLOWS_SUBDIR = Path("Apps") / "Alfred" / "Workflows"

CMD, OPT, CTRL, SHIFT, FN = 1048576, 524288, 262144, 131072, 8388608
KEY_LEFT, KEY_RIGHT, KEY_M = 123, 124, 46

# (name, keycode, modifiers, BTT predefined action). macOS always reports Fn on arrow keys.
BTT_WINDOW_HOTKEYS: list[tuple[str, int, int, int]] = [
    ("Left half", KEY_LEFT, CTRL | OPT | CMD | FN, 19),
    ("Right half", KEY_RIGHT, CTRL | OPT | CMD | FN, 20),
    ("Maximize", KEY_M, CTRL | OPT | CMD, 21),
    ("Move to previous display", KEY_LEFT, CTRL | OPT | FN, 47),
    ("Move to next display", KEY_RIGHT, CTRL | OPT | FN, 47),
    ("Move to previous desktop", KEY_LEFT, SHIFT | OPT | FN, 151),
    ("Move to next desktop", KEY_RIGHT, SHIFT | OPT | FN, 152),
]


@dataclass(frozen=True)
class Workflow:
    bundle_id: str
    version: str
    name: str


def _workflow_from_plist(data: bytes) -> Workflow | None:
    info = cast(dict[str, Any], plistlib.loads(data))
    bundle_id = str(info.get("bundleid") or "")
    if not bundle_id:
        return None
    return Workflow(bundle_id, str(info.get("version") or ""), str(info.get("name") or bundle_id))


def read_package(package: Path) -> Workflow | None:
    """Metadata from a ``.alfredworkflow`` archive, or None if it can't be read."""
    try:
        with zipfile.ZipFile(package) as archive:
            return _workflow_from_plist(archive.read("info.plist"))
    except (OSError, KeyError, zipfile.BadZipFile, plistlib.InvalidFileException):
        return None


def workflows_dir() -> Path | None:
    for root in gdrive_candidates():
        candidate = root / WORKFLOWS_SUBDIR
        if candidate.is_dir():
            return candidate
    return None


def alfred_preferences_dir() -> Path:
    """Alfred's active preferences bundle (it may live in a sync folder)."""
    alfred_support = Path.home() / "Library" / "Application Support" / "Alfred"
    try:
        current = json.loads((alfred_support / "prefs.json").read_text(encoding="utf-8"))
        return Path(str(current["current"])).expanduser()
    except (OSError, ValueError, KeyError, TypeError):
        return alfred_support / "Alfred.alfredpreferences"


def installed_workflows(prefs: Path) -> dict[str, tuple[str, Path]]:
    """Installed workflows as ``bundle id -> (version, workflow directory)``."""
    installed: dict[str, tuple[str, Path]] = {}
    for plist in (prefs / "workflows").glob("*/info.plist"):
        try:
            workflow = _workflow_from_plist(plist.read_bytes())
        except (OSError, plistlib.InvalidFileException):
            continue
        if workflow:
            installed[workflow.bundle_id] = (workflow.version, plist.parent)
    return installed


def needs_install(workflow: Workflow, installed: dict[str, tuple[str, Path]]) -> bool:
    current = installed.get(workflow.bundle_id)
    return current is None or current[0] != workflow.version


def install_package(package: Path, target: Path) -> None:
    """Unpack a workflow into ``target``, keeping the user's saved configuration.

    ``prefs.plist`` holds values entered in the workflow's configuration sheet, which
    exported packages don't carry.
    """
    staging = target.with_name(f".{target.name}.installing")
    with zipfile.ZipFile(package) as archive:
        for member in archive.namelist():
            path = Path(member)
            if path.is_absolute() or ".." in path.parts:
                raise ValueError(f"{package.name} has an unsafe path: {member}")
        if staging.exists():
            shutil.rmtree(staging)
        archive.extractall(staging)

    user_prefs = target / "prefs.plist"
    if user_prefs.is_file():
        shutil.copy2(user_prefs, staging / "prefs.plist")
    if target.exists():
        shutil.rmtree(target)
    staging.rename(target)


def reload_workflow(bundle_id: str, attempts: int = 10) -> bool:
    """Ask Alfred to load a workflow; retries while Alfred notices the new folder."""
    script = f'tell application id "{ALFRED_BUNDLE_ID}" to reload workflow (item 1 of argv)'
    args = ["osascript", "-e", "on run argv", "-e", script, "-e", "end run", bundle_id]
    for attempt in range(attempts):
        if subprocess.run(args, capture_output=True, check=False).returncode == 0:
            return True
        if attempt < attempts - 1:
            time.sleep(0.5)
    return False


def setup_alfred() -> None:
    print_step("Alfred: workflows from Google Drive")
    if not any(Path("/Applications").glob("Alfred*.app")):
        print_warning("Alfred is not installed yet — skipping")
        return
    source = workflows_dir()
    if source is None:
        print_warning(f"No Google Drive folder {WORKFLOWS_SUBDIR} found — skipping")
        return
    prefs = alfred_preferences_dir()
    if not prefs.is_dir():
        print_warning("Alfred has no preferences yet — launch it once, then rerun")
        return

    installed = installed_workflows(prefs)
    for package in sorted(source.glob("*.alfredworkflow")):
        workflow = read_package(package)
        if workflow is None:
            print_warning(f"Can't read {package.name} (no info.plist with a bundle id)")
            continue
        if not needs_install(workflow, installed):
            print_success(f"{workflow.name} is up to date")
            continue
        current = installed.get(workflow.bundle_id)
        target = (
            current[1]
            if current
            else prefs / "workflows" / f"user.workflow.{str(uuid.uuid4()).upper()}"
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            install_package(package, target)
        except (OSError, ValueError, zipfile.BadZipFile) as e:
            print_warning(f"Could not install {workflow.name}: {e}")
            continue
        if reload_workflow(workflow.bundle_id):
            print_success(f"Installed {workflow.name} {workflow.version}")
        else:
            print_warning(
                f"Installed {workflow.name}, but Alfred didn't reload it — restart Alfred"
            )


def _btt_applescript(command: str, payload: str) -> str:
    script = [
        "on run argv",
        f'tell application "BetterTouchTool" to return {command} (item 1 of argv)',
        "end run",
    ]
    args = ["osascript", *(arg for line in script for arg in ("-e", line)), payload]
    return subprocess.run(args, capture_output=True, text=True, check=True).stdout.strip()


def _trigger_signature(trigger: dict[str, Any]) -> tuple[int, int, int]:
    actions = cast(list[dict[str, Any]], trigger.get("BTTActionsToExecute") or [trigger])
    action = actions[0].get("BTTPredefinedActionType", -1) if actions else -1
    return (
        int(trigger.get("BTTShortcutKeyCode", -1)),
        int(trigger.get("BTTShortcutModifierKeys", -1)),
        int(action),
    )


def missing_btt_triggers(existing: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Window hotkey triggers not already present in BTT, as trigger JSON objects."""
    have = {_trigger_signature(t) for t in existing}
    return [
        {
            "BTTTriggerType": 0,
            "BTTTriggerClass": "BTTTriggerTypeKeyboardShortcut",
            "BTTShortcutKeyCode": keycode,
            "BTTShortcutModifierKeys": mods,
            "BTTTriggerOnDown": 1,
            "BTTEnabled": 1,
            "BTTEnabled2": 1,
            "BTTActionsToExecute": [{"BTTPredefinedActionType": action}],
        }
        for _name, keycode, mods, action in BTT_WINDOW_HOTKEYS
        if (keycode, mods, action) not in have
    ]


def setup_btt() -> None:
    print_step("BetterTouchTool: window hotkeys")
    if not BTT_APP.exists():
        print_warning("BetterTouchTool is not installed yet — skipping")
        return
    try:
        raw = _btt_applescript("get_triggers trigger_type", "BTTTriggerTypeKeyboardShortcut")
        existing = cast(list[dict[str, Any]], json.loads(raw or "[]"))
        missing = missing_btt_triggers(existing)
        for trigger in missing:
            _btt_applescript("add_new_trigger", json.dumps(trigger))
    except (subprocess.CalledProcessError, json.JSONDecodeError) as e:
        print_warning(f"Could not configure BetterTouchTool (is it running and set up?): {e}")
        return
    print_success(f"Added {len(missing)} window hotkeys" if missing else "Window hotkeys present")


def main() -> int:
    print_header("Launcher shortcuts (Alfred + BetterTouchTool)")
    if not is_mac():
        print_step("Not macOS — skipping")
        return 0

    casks = configured_casks()
    if ALFRED_CASK in casks:
        setup_alfred()
    else:
        print_step("Alfred is not in this device's Brewfiles — skipping")
    if BTT_CASK in casks:
        setup_btt()
    else:
        print_step("BetterTouchTool is not in this device's Brewfiles — skipping")
    return 0


if __name__ == "__main__":
    sys.exit(main())
