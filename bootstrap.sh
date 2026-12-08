#!/bin/bash
# Fresh machine entry point, from a terminal or over SSH. Macs get Homebrew;
# Arch Linux (Omarchy) gets git and gh from pacman and never touches Homebrew.
set -euo pipefail

usage() {
    printf '%s\n' 'Usage: bootstrap.sh [--device-id ID] [--non-interactive] [--no-setup]'
}

fail() {
    printf '%s\n' "$*" >&2
    exit 1
}

export PATH="$HOME/.local/bin:/opt/homebrew/bin:/opt/homebrew/sbin:/usr/local/bin:$PATH"

ensure_homebrew() {
    if command -v brew >/dev/null; then
        return
    fi
    printf '%s\n' 'Installing Homebrew and the Xcode Command Line Tools…'
    local installer
    installer=$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)
    env -u GH_TOKEN -u GITHUB_TOKEN /bin/bash -c "$installer"
}

is_arch() {
    [[ "$(uname -s)" == Linux ]] && command -v pacman >/dev/null
}

ensure_arch_tools() {
    command -v git >/dev/null && command -v gh >/dev/null && return
    printf '%s\n' 'Installing git and gh with pacman…'
    local confirm=()
    [[ "$non_interactive" == false ]] || confirm=(--noconfirm)
    sudo pacman -S --needed "${confirm[@]}" git github-cli
}

if [[ "${1:-}" == --homebrew-only ]]; then
    ensure_homebrew
    exit
fi

requested_id=
non_interactive=false
run_setup=true
while (( $# )); do
    case "$1" in
        --device-id)
            (( $# >= 2 )) || fail '--device-id requires a value'
            requested_id=$2
            shift
            ;;
        --non-interactive|--force) non_interactive=true ;;
        --no-setup) run_setup=false ;;
        -h|--help) usage; exit 0 ;;
        *) usage >&2; fail "Unknown option: $1" ;;
    esac
    shift
done

id_file="$HOME/.device_id"
device_id=
if [[ -f "$id_file" ]]; then
    IFS= read -r device_id < "$id_file" || true
    [[ -n "$device_id" ]] || fail "$id_file is empty. Set it to this Mac's device id."
fi
if [[ -n "$device_id" && -n "$requested_id" && "$device_id" != "$requested_id" ]]; then
    fail "This Mac already has device id '$device_id'; refusing to change it to '$requested_id'."
fi
device_id=${device_id:-$requested_id}
if [[ -z "$device_id" && "$non_interactive" == false ]]; then
    read -r -p 'Device id (e.g. mac.personal): ' device_id </dev/tty
fi
[[ "$device_id" =~ ^[a-z][a-z0-9-]*(\.[a-z][a-z0-9-]*)*$ ]] ||
    fail 'Set a valid device id with --device-id (e.g. mac.personal).'

repository=joshm1/dotfiles
public="$HOME/projects/$repository"
private="$public-private"
private_link="$HOME/.dotfiles-private"
public_link="$HOME/.dotfiles"
if [[ -e "$private_link" || -L "$private_link" ]]; then
    [[ "$private_link" -ef "$private" || "$(readlink "$private_link")" == "$private" ]] ||
        fail "$private_link already points to a different tree. Run $public/setup to configure that tree."
fi

if is_arch; then
    ensure_arch_tools
elif [[ "$non_interactive" == true ]]; then
    NONINTERACTIVE=1 ensure_homebrew </dev/null
else
    ensure_homebrew
fi
command -v gh >/dev/null || env -u GH_TOKEN -u GITHUB_TOKEN brew install gh
if ! gh auth status --hostname github.com >/dev/null 2>&1; then
    [[ "$non_interactive" == false ]] ||
        fail 'GitHub authentication is required. Supply GH_TOKEN for this run.'
    # Setup links ~/.config/gh/hosts.yml into the private checkout.
    auth_dir=$(mktemp -d)
    trap 'rm -f "$auth_dir/hosts.yml" "$auth_dir/config.yml"; rmdir "$auth_dir" 2>/dev/null || true' EXIT
    GH_CONFIG_DIR="$auth_dir" gh auth login --hostname github.com --web --git-protocol https </dev/tty
    GH_TOKEN=$(GH_CONFIG_DIR="$auth_dir" gh auth token --hostname github.com)
    export GH_TOKEN
fi

index=${GIT_CONFIG_COUNT:-0}
export "GIT_CONFIG_KEY_$index=credential.https://github.com.helper" "GIT_CONFIG_VALUE_$index="
((index += 1))
export "GIT_CONFIG_KEY_$index=credential.https://github.com.helper" "GIT_CONFIG_VALUE_$index=!gh auth git-credential"
export GIT_CONFIG_COUNT=$((index + 1))

sync_repo() {
    local name=$1 path=$2
    if [[ -d "$path/.git" ]]; then
        git -C "$path" pull --ff-only --quiet ||
            printf 'Could not fast-forward %s. Using the existing checkout.\n' "$path" >&2
    else
        git clone "https://github.com/$name.git" "$path"
    fi
}

mkdir -p "$(dirname "$public")"
sync_repo "$repository" "$public"
sync_repo "$repository-private" "$private"
[[ -e "$public_link" ]] || ln -s "$public" "$public_link"
[[ -e "$private_link" ]] || ln -s "$private" "$private_link"
if [[ ! -f "$id_file" ]]; then
    (set -o noclobber; printf '%s\n' "$device_id" > "$id_file")
fi
[[ "$(cat "$id_file")" == "$device_id" ]] || fail "Device id changed during bootstrap: $id_file"

if [[ "$run_setup" == false ]]; then
    printf 'Cloned to %s and %s. Run %s/setup when ready.\n' "$public" "$private" "$public"
    exit 0
fi

# Keep preexisting SSH access when setup replaces ~/.ssh with the private tree.
keys="$private/home/.ssh/authorized_keys"
if [[ ! -L "$HOME/.ssh" && -f "$HOME/.ssh/authorized_keys" && ! -e "$keys" && ! -L "$keys" ]]; then
    (umask 077; set -o noclobber; cat "$HOME/.ssh/authorized_keys" > "$keys")
fi

# The parent mise config reads 1Password secrets before a fresh Mac is signed in.
export MISE_IGNORED_CONFIG_PATHS="${MISE_IGNORED_CONFIG_PATHS:+$MISE_IGNORED_CONFIG_PATHS:}$HOME/projects/joshm1/mise.toml"
if [[ "$non_interactive" == true ]]; then
    GIT_TERMINAL_PROMPT=0 "$public/setup" </dev/null
else
    "$public/setup"
fi
