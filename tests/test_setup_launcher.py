from __future__ import annotations

import plistlib
import zipfile
from pathlib import Path

import pytest

from dotfiles_scripts import setup_launcher
from dotfiles_scripts.setup_homebrew import casks_in_brewfile


def test_casks_in_brewfile_ignores_commented_casks() -> None:
    text = """cask 'alfred'   # launcher
# cask 'bettertouchtool'
  cask "raycast"
brew 'jq'
"""
    assert casks_in_brewfile(text) == {"alfred", "raycast"}


def _package(path: Path, version: str, files: dict[str, bytes] | None = None) -> Path:
    with zipfile.ZipFile(path, "w") as archive:
        info = {"bundleid": "com.example.shortcuts", "version": version, "name": "Shortcuts"}
        archive.writestr("info.plist", plistlib.dumps(info))
        for name, data in (files or {}).items():
            archive.writestr(name, data)
    return path


def test_read_package_and_needs_install(tmp_path: Path) -> None:
    workflow = setup_launcher.read_package(_package(tmp_path / "a.alfredworkflow", "1.2"))
    assert workflow == setup_launcher.Workflow("com.example.shortcuts", "1.2", "Shortcuts")
    assert workflow is not None

    old = {"com.example.shortcuts": ("1.1", tmp_path)}
    same = {"com.example.shortcuts": ("1.2", tmp_path)}
    assert setup_launcher.needs_install(workflow, {})
    assert setup_launcher.needs_install(workflow, old)
    assert not setup_launcher.needs_install(workflow, same)


def test_install_package_replaces_files_and_keeps_user_prefs(tmp_path: Path) -> None:
    prefs = tmp_path / "Alfred.alfredpreferences"
    target = prefs / "workflows" / "user.workflow.ABC"
    target.mkdir(parents=True)
    (target / "stale.py").write_text("old", encoding="utf-8")
    (target / "prefs.plist").write_bytes(plistlib.dumps({"token": "kept"}))

    package = _package(tmp_path / "b.alfredworkflow", "2.0", {"otp.py": b"print('new')"})
    setup_launcher.install_package(package, target)

    assert sorted(p.name for p in target.iterdir()) == ["info.plist", "otp.py", "prefs.plist"]
    assert plistlib.loads((target / "prefs.plist").read_bytes()) == {"token": "kept"}
    assert setup_launcher.installed_workflows(prefs) == {"com.example.shortcuts": ("2.0", target)}


def test_install_package_keeps_executable_scripts(tmp_path: Path) -> None:
    package = tmp_path / "d.alfredworkflow"
    with zipfile.ZipFile(package, "w") as archive:
        archive.writestr("info.plist", plistlib.dumps({"bundleid": "com.example.x"}))
        script = zipfile.ZipInfo("view.py")
        script.external_attr = 0o755 << 16
        archive.writestr(script, b"#!/usr/bin/python3\n")
    target = tmp_path / "workflows" / "user.workflow.ABC"
    setup_launcher.install_package(package, target)
    assert (target / "view.py").stat().st_mode & 0o777 == 0o755


def test_install_package_rejects_paths_outside_target(tmp_path: Path) -> None:
    target = tmp_path / "workflows" / "user.workflow.ABC"
    package = _package(tmp_path / "c.alfredworkflow", "1.0", {"../escape.py": b""})
    with pytest.raises(ValueError):
        setup_launcher.install_package(package, target)
    assert not (tmp_path / "workflows" / "escape.py").exists()


def test_set_workflow_config_merges_saved_values(tmp_path: Path) -> None:
    (tmp_path / "prefs.plist").write_bytes(plistlib.dumps({"token": "kept"}))
    assert setup_launcher.set_workflow_config(tmp_path, {"mode": "fast"})
    assert not setup_launcher.set_workflow_config(tmp_path, {"mode": "fast"})
    saved = plistlib.loads((tmp_path / "prefs.plist").read_bytes())
    assert saved == {"token": "kept", "mode": "fast"}
    assert setup_launcher.set_workflow_config(tmp_path / "fresh", {}) is False


def test_parse_config_requires_key_value_pairs() -> None:
    assert setup_launcher.parse_config(["a=1", "b=x=y", "c="]) == {"a": "1", "b": "x=y", "c": ""}
    with pytest.raises(ValueError):
        setup_launcher.parse_config(["novalue"])


def test_install_from_path_and_configure(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    prefs = tmp_path / "Alfred.alfredpreferences"
    (prefs / "workflows").mkdir(parents=True)
    monkeypatch.setattr(setup_launcher, "alfred_prefs_or_warn", lambda: prefs)
    reloaded: list[str] = []
    monkeypatch.setattr(setup_launcher, "reload_workflow", lambda b: reloaded.append(b) or True)
    package = _package(tmp_path / "d.alfredworkflow", "3.0")

    config = ["com.example.shortcuts", "mode=fast"]
    assert setup_launcher.configure_alfred([package], config) == 0
    ((version, target),) = setup_launcher.installed_workflows(prefs).values()
    assert version == "3.0"
    assert plistlib.loads((target / "prefs.plist").read_bytes()) == {"mode": "fast"}
    assert reloaded == ["com.example.shortcuts", "com.example.shortcuts"]

    assert setup_launcher.configure_alfred([package], config) == 0
    assert len(reloaded) == 2
    assert setup_launcher.configure_alfred([], ["com.example.shortcuts", "bad"]) == 1


def test_main_without_arguments_ignores_the_callers_argv(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["setup", "--unrelated"])
    monkeypatch.setattr(setup_launcher, "is_mac", lambda: False)
    assert setup_launcher.main() == 0


def test_read_package_rejects_non_workflows(tmp_path: Path) -> None:
    not_zip = tmp_path / "broken.alfredworkflow"
    not_zip.write_text("nope", encoding="utf-8")
    no_bundle = tmp_path / "unnamed.alfredworkflow"
    with zipfile.ZipFile(no_bundle, "w") as archive:
        archive.writestr("info.plist", plistlib.dumps({"name": "Unnamed"}))

    assert setup_launcher.read_package(not_zip) is None
    assert setup_launcher.read_package(no_bundle) is None


def test_missing_btt_triggers_skips_existing_hotkeys() -> None:
    maximize = {
        "BTTShortcutKeyCode": setup_launcher.KEY_M,
        "BTTShortcutModifierKeys": setup_launcher.CTRL | setup_launcher.OPT | setup_launcher.CMD,
        "BTTActionsToExecute": [{"BTTPredefinedActionType": 21}],
    }
    missing = setup_launcher.missing_btt_triggers([maximize])
    assert len(missing) == len(setup_launcher.BTT_WINDOW_HOTKEYS) - 1
    assert all(t["BTTShortcutKeyCode"] != setup_launcher.KEY_M for t in missing)
