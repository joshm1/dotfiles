from pathlib import Path

import pytest

from dotfiles_scripts import setup_utils


def _set_home(monkeypatch: pytest.MonkeyPatch, home: Path) -> None:
    def fake_home(_path_type: type[Path]) -> Path:
        return home

    monkeypatch.setattr(Path, "home", classmethod(fake_home))


@pytest.fixture
def homes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    source_home = tmp_path / "private-home"
    target_home = tmp_path / "target-home"
    source_home.mkdir()
    target_home.mkdir()
    monkeypatch.setattr(setup_utils, "_read_device_id", lambda: "mac.primary")
    monkeypatch.setattr(setup_utils, "_backup_dir", None)
    _set_home(monkeypatch, target_home)
    return source_home, target_home


def _backups(target_home: Path) -> list[Path]:
    return sorted(target_home.glob(".dotfiles.*.bck"))


def test_symlinks_override_with_base_file_links_once(
    homes: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    source_home, target_home = homes
    gh = source_home / ".config" / "gh"
    gh.mkdir(parents=True)
    (gh / ".dotfiles.yaml").write_text(
        "symlinks:\n  hosts.yml:\n    use: hosts.yml.${device_id}\n", encoding="utf-8"
    )
    (gh / "hosts.yml").write_text("base\n", encoding="utf-8")
    (gh / "hosts.yml.mac.primary").write_text("primary\n", encoding="utf-8")

    assert setup_utils.symlink_home_dir(source_home)
    target = target_home / ".config" / "gh" / "hosts.yml"
    assert target.resolve() == (gh / "hosts.yml.mac.primary").resolve()
    assert _backups(target_home) == []

    monkeypatch.setattr(setup_utils, "_backup_dir", None)
    assert setup_utils.symlink_home_dir(source_home)
    assert target.resolve() == (gh / "hosts.yml.mac.primary").resolve()
    assert _backups(target_home) == []


def test_same_named_targets_back_up_without_colliding(homes: tuple[Path, Path]) -> None:
    source_home, target_home = homes
    for vault_dir in (".agents", ".claude"):
        skills = source_home / "Vault" / vault_dir / "skills"
        skills.mkdir(parents=True)
        (skills / setup_utils.SYMLINK_DIR_TAG).touch()
        existing = target_home / "Vault" / vault_dir / "skills"
        existing.mkdir(parents=True)
        (existing / "SKILL.md").write_text(vault_dir, encoding="utf-8")

    assert setup_utils.symlink_home_dir(source_home)

    [backup_dir] = _backups(target_home)
    for vault_dir in (".agents", ".claude"):
        backed_up = backup_dir / "Vault" / vault_dir / "skills" / "SKILL.md"
        assert backed_up.read_text(encoding="utf-8") == vault_dir
