import os
import shutil
import subprocess
from pathlib import Path

import pytest

from dotfiles_scripts import setup_homebrew, setup_utils

BOOTSTRAP = Path(__file__).resolve().parents[1] / "bootstrap.sh"


@pytest.mark.parametrize("mode", [[], ["--non-interactive"]], ids=["local", "ssh"])
def test_bootstrap_runs_setup_with_the_selected_device(tmp_path: Path, mode: list[str]) -> None:
    bin_dir = tmp_path / ".local/bin"
    bin_dir.mkdir(parents=True)

    def stub(name: str, source: str) -> None:
        path = bin_dir / name
        path.write_text("#!/bin/sh\nset -eu\n" + source + "\n")
        path.chmod(0o755)

    stub("uname", "echo Darwin")
    stub("brew", "exit 0")
    stub("gh", 'test "$1" = auth && test "$2" = status && test "$GH_TOKEN" = test-token')
    stub(
        "git",
        """
        test "$1" = clone
        test "$GIT_CONFIG_VALUE_1" = '!gh auth git-credential'
        mkdir -p "$3/.git"
        case "$2" in
            */dotfiles.git)
                cat > "$3/setup" <<'SH'
#!/bin/sh
set -eu
test "$(cat "$HOME/.device_id")" = mac.personal
test -d "$HOME/.dotfiles-private/.git"
test -f "$HOME/.dotfiles-private/home/.ssh/authorized_keys"
test "$MISE_IGNORED_CONFIG_PATHS" = "$HOME/projects/joshm1/mise.toml"
printf 'ran shared setup\\n'
SH
                chmod +x "$3/setup"
                ;;
            */dotfiles-private.git) mkdir -p "$3/home/.ssh" ;;
            *) exit 1 ;;
        esac
        """,
    )
    ssh = tmp_path / ".ssh"
    ssh.mkdir()
    (ssh / "authorized_keys").write_text("existing key\n")
    if not mode:
        (tmp_path / ".dotfiles-private").symlink_to(tmp_path / "projects/joshm1/dotfiles-private")
    env = {"HOME": str(tmp_path), "PATH": os.defpath, "GH_TOKEN": "test-token"}
    args = ["/bin/bash", str(BOOTSTRAP), "--device-id"]
    result = subprocess.run(
        [*args, "mac.personal", *mode], env=env, capture_output=True, text=True, check=True
    )
    assert result.stdout == "ran shared setup\n"
    copied = tmp_path / ".dotfiles-private/home/.ssh/authorized_keys"
    assert copied.read_text() == "existing key\n"
    assert copied.stat().st_mode & 0o777 == 0o600

    conflict = subprocess.run(
        [*args, "mac.primary", *mode], env=env, capture_output=True, text=True
    )
    assert conflict.returncode != 0
    assert "already has device id 'mac.personal'" in conflict.stderr
    assert (tmp_path / ".device_id").read_text() == "mac.personal\n"


def test_bootstrap_on_arch_installs_with_pacman_and_stops_before_setup(tmp_path: Path) -> None:
    bin_dir = tmp_path / ".local/bin"
    bin_dir.mkdir(parents=True)
    log = tmp_path / "calls.log"

    def stub(name: str, source: str) -> None:
        path = bin_dir / name
        path.write_text("#!/bin/sh\nset -eu\n" + source + "\n")
        path.chmod(0o755)

    stub("uname", "echo Linux")
    stub("brew", f'echo "brew $*" >> {log}; exit 1')
    stub("sudo", f'echo "sudo $*" >> {log}; exec "$@"')
    gh = 'test "$1" = auth && test "$2" = status && test "$GH_TOKEN" = test-token'
    stub(
        "pacman",
        f"""
        echo "pacman $*" >> {log}
        printf '#!/bin/sh\\n%s\\n' '{gh}' > {bin_dir}/gh
        chmod +x {bin_dir}/gh
        """,
    )
    stub(
        "git",
        """
        test "$1" = clone
        mkdir -p "$3/.git"
        printf '#!/bin/sh\\necho ran shared setup\\n' > "$3/setup"
        chmod +x "$3/setup"
        """,
    )
    # Only basic tools on PATH, so a host's own git or gh can't stand in for pacman's.
    sys_bin = tmp_path / "sys-bin"
    sys_bin.mkdir()
    for tool in ["cat", "chmod", "dirname", "ln", "mkdir", "readlink", "rm"]:
        (sys_bin / tool).symlink_to(shutil.which(tool))
    env = {"HOME": str(tmp_path), "PATH": str(sys_bin), "GH_TOKEN": "test-token"}
    args = ["/bin/bash", str(BOOTSTRAP), "--device-id", "linux.omarchy", "--no-setup"]
    for _ in range(2):
        result = subprocess.run(args, env=env, capture_output=True, text=True, check=True)
        assert "ran shared setup" not in result.stdout
        assert "Run " in result.stdout

    assert log.read_text().splitlines() == [
        "sudo pacman -S --needed git github-cli",
        "pacman -S --needed git github-cli",
    ]
    assert (tmp_path / ".device_id").read_text() == "linux.omarchy\n"
    private = tmp_path / "projects/joshm1/dotfiles-private"
    assert (tmp_path / ".dotfiles-private").resolve() == private
    public = tmp_path / "projects/joshm1/dotfiles"
    assert (tmp_path / ".dotfiles").resolve() == public
    assert (public / ".git").is_dir()


def test_device_casks_override_base_config_before_home_symlinks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    base = tmp_path / "home/.config/dotfiles/.dotfiles-config"
    base.parent.mkdir(parents=True)
    base.write_text('export PROVISION_CASKS="google-chrome 1password google-drive"\n')
    office = base.with_name(".dotfiles-config.mac.work.office")
    office.write_text('export PROVISION_CASKS="1password orbstack" # office\n')
    monkeypatch.setattr(setup_homebrew, "get_private_dotfiles", lambda: tmp_path)
    monkeypatch.setattr(setup_utils, "_read_device_id", lambda: "mac.work.office")
    commands: list[list[str]] = []

    def run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        commands.append(cmd)
        missing = cmd[1] == "list" and cmd[-1] == "orbstack"
        return subprocess.CompletedProcess(cmd, int(missing))

    monkeypatch.setattr(setup_homebrew, "run_cmd", run)
    assert setup_homebrew.install_device_casks()
    assert commands == [
        ["brew", "list", "--cask", "1password"],
        ["brew", "list", "--cask", "orbstack"],
        ["brew", "install", "--cask", "orbstack"],
    ]
    commands.clear()
    office.write_text('export PROVISION_CASKS=""\n')
    assert setup_homebrew.install_device_casks()
    assert commands == []
