#!/usr/bin/env python3
"""Setup Homebrew and install packages from Brewfiles."""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

from dotfiles_scripts.setup_device_id import get_device_id
from dotfiles_scripts.setup_utils import (
    DOTFILES_REPO,
    create_symlink,
    get_private_dotfiles,
    is_mac,
    print_header,
    print_step,
    print_success,
    print_warning,
    read_dotfiles_config,
    run_cmd,
)

DEFAULT_CASKS = "google-chrome 1password google-drive"


_CASK_LINE = re.compile(r"""^\s*cask\s+['"]([^'"]+)['"]""")


def provisioned_casks() -> list[str]:
    """Casks from the device's ``PROVISION_CASKS`` setting (or the defaults)."""
    private = get_private_dotfiles()
    base = private / "home/.config/dotfiles/.dotfiles-config" if private else None
    value = read_dotfiles_config("PROVISION_CASKS", base=base)
    return " ".join(shlex.split(DEFAULT_CASKS if value is None else value, comments=True)).split()


def casks_in_brewfile(text: str) -> set[str]:
    """Cask names declared on uncommented ``cask '...'`` lines."""
    return {m.group(1) for line in text.splitlines() if (m := _CASK_LINE.match(line))}


def configured_casks() -> set[str]:
    """Every cask this device is set up to install, from Brewfiles and ``PROVISION_CASKS``."""
    casks = set(provisioned_casks())
    for brewfile in get_brewfiles():
        casks |= casks_in_brewfile(brewfile.read_text(encoding="utf-8"))
    return casks


def install_device_casks() -> bool:
    """Install the configured casks on every pass, including after a config change."""
    for cask in provisioned_casks():
        listed = run_cmd(["brew", "list", "--cask", cask], check=False, capture=True)
        if listed.returncode:
            try:
                run_cmd(["brew", "install", "--cask", cask])
            except subprocess.CalledProcessError:
                print_warning(f"Failed to install {cask}")
                return False
    return True


def is_homebrew_installed() -> bool:
    """Check if Homebrew is installed."""
    return shutil.which("brew") is not None


def install_homebrew() -> bool:
    """Install Homebrew."""
    print_step("Installing Homebrew...")

    try:
        subprocess.run(
            ["/bin/bash", str(DOTFILES_REPO / "bootstrap.sh"), "--homebrew-only"],
            check=True,
        )

        # Add to zprofile
        zprofile = Path.home() / ".zprofile"
        brew_dir = Path("/opt/homebrew/bin")
        if not (brew_dir / "brew").is_file():
            brew_dir = Path("/usr/local/bin")
        brew_init = f'eval "$({brew_dir}/brew shellenv)"'

        if zprofile.exists():
            content = zprofile.read_text()
            if brew_init not in content:
                with zprofile.open("a") as f:
                    f.write("\n# Set PATH, MANPATH, etc., for Homebrew.\n")
                    f.write(f"{brew_init}\n")
        else:
            zprofile.write_text(f"# Set PATH, MANPATH, etc., for Homebrew.\n{brew_init}\n")

        os.environ["PATH"] = os.pathsep.join((str(brew_dir), os.environ.get("PATH", "")))

        print_success("Homebrew installed")
        return True

    except subprocess.CalledProcessError as e:
        print_warning(f"Failed to install Homebrew: {e}")
        return False


def get_brewfiles() -> list[Path]:
    """Get all Brewfiles to install, including device-specific ones from Dropbox."""
    brewfiles: list[Path] = []
    homebrew_dir = DOTFILES_REPO / "homebrew"

    # Get Brewfiles from dotfiles repo
    for brewfile in sorted(homebrew_dir.glob("Brewfile*")):
        if brewfile.name.startswith(".") or ".lock.json" in brewfile.name:
            continue
        brewfiles.append(brewfile)

    # Check for device-specific Brewfiles in ~/.dotfiles-private/homebrew/
    device_id = get_device_id()
    private = get_private_dotfiles()
    if device_id and private is not None:
        private_homebrew = private / "homebrew"
        if private_homebrew.exists():
            # Look for device-specific Brewfiles (e.g., Brewfile-macbook-pro)
            device_brewfile = private_homebrew / f"Brewfile-{device_id}"
            if device_brewfile.exists():
                print_step(f"Found device-specific Brewfile: {device_brewfile}")
                brewfiles.append(device_brewfile)

            # Also look for any Brewfile-casks-{device_id}
            device_casks = private_homebrew / f"Brewfile-casks-{device_id}"
            if device_casks.exists():
                print_step(f"Found device-specific casks: {device_casks}")
                brewfiles.append(device_casks)

    return brewfiles


def brewfiles_digest(brewfiles: list[Path]) -> str:
    digest = hashlib.sha256()
    for brewfile in brewfiles:
        digest.update(f"{brewfile}\0".encode())
        digest.update(brewfile.read_bytes())
        digest.update(b"\0")
    return digest.hexdigest()


def run_brew_bundle() -> bool:
    """Run brew bundle for all Brewfiles, again whenever any of them changes."""
    homebrew_dir = DOTFILES_REPO / "homebrew"
    installed_marker = homebrew_dir / ".installed"

    # Symlink main Brewfile to home
    main_brewfile = homebrew_dir / "Brewfile"
    if main_brewfile.exists():
        create_symlink(main_brewfile, Path.home() / "Brewfile")

    brewfiles = get_brewfiles()
    digest = brewfiles_digest(brewfiles)
    if installed_marker.is_file() and installed_marker.read_text().strip() == digest:
        print_step("Homebrew bundle up to date with the Brewfiles")
        return True

    print_step("Running brew bundle...")
    complete = True
    for brewfile in brewfiles:
        print_step(f"Installing from {brewfile.name}...")
        try:
            run_cmd(["brew", "bundle", f"--file={brewfile}"])
        except subprocess.CalledProcessError:
            print_warning(f"Some packages from {brewfile.name} failed to install")
            complete = False

    # Without the marker, the next run retries whatever failed.
    if complete:
        installed_marker.write_text(f"{digest}\n")
        print_success("Homebrew bundle complete")

    return complete


def main() -> int:
    """Main entry point."""
    print_header("Setting up Homebrew")

    if not is_mac():
        print_step("Not macOS — skipping Homebrew (Linux tooling comes from mise + apt)")
        return 0

    if not is_homebrew_installed():
        if not install_homebrew():
            return 1
    else:
        print_success("Homebrew already installed")

    if not install_device_casks():
        return 1
    run_brew_bundle()

    print_success("Homebrew setup complete!")
    return 0


if __name__ == "__main__":
    sys.exit(main())
