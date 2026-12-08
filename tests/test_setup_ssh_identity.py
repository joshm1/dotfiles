from pathlib import Path

import pytest

from dotfiles_scripts import setup_ssh_identity


def _setup(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, list[str]]:
    private_ssh = tmp_path / "private/home/.ssh"
    private_ssh.mkdir(parents=True)
    monkeypatch.setattr(setup_ssh_identity, "PRIVATE_DOTFILES", tmp_path / "private")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    calls: list[str] = []
    monkeypatch.setattr(setup_ssh_identity, "_resolve_backend", lambda: "disk-keys")
    monkeypatch.setattr(setup_ssh_identity, "_swap_identity_symlink", lambda *_: True)
    monkeypatch.setattr(
        setup_ssh_identity, "_pull_keys_from_op", lambda: calls.append("op") or True
    )
    monkeypatch.setattr(setup_ssh_identity, "_pull_keys_now", lambda: calls.append("bucket"))
    return private_ssh, calls


def test_skips_when_home_ssh_is_a_local_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, calls = _setup(tmp_path, monkeypatch)
    (tmp_path / ".ssh").mkdir()

    assert setup_ssh_identity.main() == 0
    assert calls == []


def test_pulls_keys_when_home_ssh_is_the_private_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    private_ssh, calls = _setup(tmp_path, monkeypatch)
    (tmp_path / ".ssh").symlink_to(private_ssh)

    assert setup_ssh_identity.main() == 0
    assert calls == ["op"]


@pytest.mark.parametrize(
    ("answers", "expected"), [(["s"], True), (["b"], False), (["r", "b"], False)]
)
def test_asks_what_to_do_when_op_has_no_account(
    monkeypatch: pytest.MonkeyPatch, answers: list[str], expected: bool
) -> None:
    from dotfiles_scripts import op_ssh

    monkeypatch.setattr(setup_ssh_identity.shutil, "which", lambda _: "/usr/bin/op")
    monkeypatch.setattr(setup_ssh_identity.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(op_ssh, "op_has_account", lambda: False)
    replies = iter(answers)
    monkeypatch.setattr("builtins.input", lambda _: next(replies))

    assert setup_ssh_identity._pull_keys_from_op() is expected  # pyright: ignore[reportPrivateUsage]
    assert next(replies, None) is None
