import pytest

from dotfiles_scripts import setup_op_cli


@pytest.fixture
def op_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup_op_cli.shutil, "which", lambda _: "/usr/bin/op")


def test_warns_and_continues_when_op_is_missing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(setup_op_cli.shutil, "which", lambda _: None)

    assert setup_op_cli.main() == 0
    assert "not installed" in capsys.readouterr().out


@pytest.mark.usefixtures("op_installed")
def test_warns_without_prompting_when_not_a_terminal(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(setup_op_cli, "op_has_account", lambda: False)
    monkeypatch.setattr(setup_op_cli.sys.stdin, "isatty", lambda: False)

    assert setup_op_cli.main() == 0
    assert "Integrate with 1Password CLI" in capsys.readouterr().out


@pytest.mark.usefixtures("op_installed")
def test_retries_until_op_has_an_account(monkeypatch: pytest.MonkeyPatch) -> None:
    accounts = iter([False, True])
    monkeypatch.setattr(setup_op_cli, "op_has_account", lambda: next(accounts))
    monkeypatch.setattr(setup_op_cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda _: "r")

    assert setup_op_cli.main() == 0
    assert next(accounts, None) is None


@pytest.mark.usefixtures("op_installed")
def test_continue_stops_asking(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(setup_op_cli, "op_has_account", lambda: False)
    monkeypatch.setattr(setup_op_cli.sys.stdin, "isatty", lambda: True)
    answers = iter(["c"])
    monkeypatch.setattr("builtins.input", lambda _: next(answers))

    assert setup_op_cli.main() == 0
