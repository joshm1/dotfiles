from pathlib import Path

import pytest

from dotfiles_scripts import setup_coding_tools


def test_strips_git_ai_absolute_path_block_from_repo_rc(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    (repo / "home").mkdir(parents=True)
    zshrc = repo / "home/.zshrc"
    zshrc.write_text(
        'export PATH="$HOME/.git-ai/bin:$PATH"\n'
        "alias ll=ls\n"
        "\n# Added by git-ai installer on Sun Dec  6 22:46:55 2026\n"
        'export PATH="/home/someone/.git-ai/bin:$PATH"\n'
    )
    home = tmp_path / "home"
    home.mkdir()
    (home / ".zshrc").symlink_to(zshrc)
    (home / ".bashrc").write_text(
        '# Added by git-ai installer on X\nexport PATH="/x/.git-ai/bin:$PATH"\n'
    )
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(setup_coding_tools, "DOTFILES_REPO", repo)
    monkeypatch.setattr(setup_coding_tools, "PRIVATE_DOTFILES", tmp_path / "private")

    setup_coding_tools._strip_git_ai_rc_lines()  # pyright: ignore[reportPrivateUsage]

    assert zshrc.read_text() == 'export PATH="$HOME/.git-ai/bin:$PATH"\nalias ll=ls\n'
    # Not a repo file: left for its owner.
    assert "git-ai installer" in (home / ".bashrc").read_text()
