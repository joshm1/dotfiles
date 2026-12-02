# Install

## Fresh Machine (recommended)

On a fresh or reset Mac, open Terminal and run the bootstrap with its
existing device id. For a new device, use its configured id.

```bash
bash <(curl -fsSL https://raw.githubusercontent.com/joshm1/dotfiles/main/bootstrap.sh) --device-id mac.personal
```

The bootstrap installs Homebrew and the Command Line Tools, signs in to
GitHub if needed, clones both dotfiles repos, then runs `./setup`. SSH
provisioning runs the same bootstrap. Both modes use the device's
`.dotfiles-config` hierarchy, including `PROVISION_CASKS`, and run the
same private setup hooks.

Sign into the apps on the Mac after setup. Once 1Password is signed in and
its CLI integration is enabled, rerun `./setup` to render secrets and
finish any hooks that need them. If the device uses cloud runtime sync,
sign into its cloud app before rerunning setup.

## Existing Machine

To reapply configuration on an existing Mac:

```bash
cd ~/projects/joshm1/dotfiles
./setup
```

# Post-Install

- [ ] Install CleanShot X license: https://licenses.cleanshot.com/
- [ ] Setup Default Obsidian vault at `~/Obsidian`

# Machine-specific configuration

Device options live in the private dotfiles tree. Setup reads the base
file followed by every dotted prefix of `~/.device_id`; the most specific
assignment wins. For `mac.personal`, the files are:

```
~/.dotfiles-private/home/.config/dotfiles/.dotfiles-config
~/.dotfiles-private/home/.config/dotfiles/.dotfiles-config.mac
~/.dotfiles-private/home/.config/dotfiles/.dotfiles-config.mac.personal
```

Available settings:

* `ENABLE_ZPROF=yes` - enable zsh startup profiling
* `ANTIGEN_BUNDLE_NODE=y` - enable Node.js completion bundles (npm/yarn tab completion)
* `PROVISION_CASKS="google-chrome 1password google-drive"` - casks to install alongside the shared Brewfiles. An empty value skips this list.

# GPG Keys (Optional)

To auto-generate GPG keys during setup, create `~/Dropbox/dotfiles/.gpg-keys.yaml`:

```yaml
keys:
  - name: Your Name
    email: personal@example.com
  - name: Your Name
    email: work@example.com
```

The `setup-gpg` script will:
- Skip keys that already exist (matched by email)
- Generate 4096-bit RSA keys with no passphrase
- Keys never expire

Run manually with: `uv run setup-gpg`
