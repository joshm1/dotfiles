# Load device ID for device-specific config (e.g., mac.personal, macbook-pro.work)
[[ -f "$HOME/.device_id" ]] && _device_id=$(<"$HOME/.device_id")

# Source hierarchical config files
# For device_id=mac.personal: sources base, base.mac, base.mac.personal (if they exist)
_source_hierarchy() {
  local base="$1" id="$2" prefix=""
  test -f "$base" && source "$base"
  [[ -z "$id" ]] && return
  for segment in ${(s:.:)id}; do
    prefix="${prefix:+$prefix.}$segment"
    test -f "$base.$prefix" && source "$base.$prefix"
  done
}

# Machine-specific env vars (symlinked from ~/.dotfiles-private/home/.config/dotfiles/)
_source_hierarchy "$HOME/.config/dotfiles/.dotfiles-config" "$_device_id"

# Private config sourced before everything else
_source_hierarchy "$HOME/.zshrc.before" "$_device_id"

# var $1 is truthy if it starts with "y", equals "true", or equals "1"
bool() {
  [[ $1 = y* || $1 = true || $1 = 1 ]]
}

# Platform detection
is_macos() { [[ "$OSTYPE" == darwin* ]] }
is_linux() { [[ "$OSTYPE" == linux* ]] }

# set ENABLE_ZPROF=yes in ~/.dotfiles-config to enable
enable_zprof() { bool $ENABLE_ZPROF }
enable_zprof && zmodload zsh/zprof

# direnv export: Silently set up environment vars BEFORE instant prompt (no console output)
# This is needed to prevent "direnv: unloading" messages during instant prompt
(( ${+commands[direnv]} )) && emulate zsh -c "$(direnv export zsh)"

# Enable Powerlevel10k instant prompt. Should stay close to the top of ~/.zshrc.
# Initialization code that may require console input (password prompts, [y/n]
# confirmations, etc.) must go above this block; everything else may go below.
if [[ -r "${XDG_CACHE_HOME:-$HOME/.cache}/p10k-instant-prompt-${(%):-%n}.zsh" ]]; then
  source "${XDG_CACHE_HOME:-$HOME/.cache}/p10k-instant-prompt-${(%):-%n}.zsh"
fi

export LANG=en_US.UTF-8

# Preferred editor for local and remote sessions
export VISUAL='nvim'
export EDITOR="$VISUAL"
export GIT_EDITOR="$EDITOR"
export FZF_DEFAULT_COMMAND='ag -g ""'

# Helper for conditional node.js plugin loading
is_node_enabled() { [[ "$ANTIGEN_BUNDLE_NODE" = y* ]] }

# Antidote plugin manager (Homebrew on macOS / linuxbrew on Linux, or a clone in
# ~/.antidote on Arch, made by setup_zsh). Guarded so a box without antidote
# doesn't abort the whole shell on `source`.
_antidote="${HOMEBREW_PREFIX:-/opt/homebrew}/opt/antidote/share/antidote/antidote.zsh"
[[ -f "$_antidote" ]] || _antidote="$HOME/.antidote/antidote.zsh"
if [[ -f "$_antidote" ]]; then
  source "$_antidote"
  antidote load

  # Conditional node.js plugins (set ANTIGEN_BUNDLE_NODE=y in dotfiles-config)
  if is_node_enabled; then
    antidote bundle lukechilds/zsh-better-npm-completion
    antidote bundle g-plane/zsh-yarn-autocompletions
  fi
fi
unset _antidote

# Autoload custom functions from ~/.zsh/functions
fpath=(~/.zsh/functions $fpath)
autoload -Uz ~/.zsh/functions/*(.:t) 2>/dev/null

# Autoload private functions from the cloud-synced dotfiles tree (if mounted).
# ~/.dotfiles-private is a symlink set up at machine bootstrap that points to
# whichever cloud provider holds the user's private configs (Google Drive,
# Dropbox, ...).
_private_functions="$HOME/.dotfiles-private/zsh_functions"
if [[ -d "$_private_functions" ]]; then
  fpath=("$_private_functions" $fpath)
  autoload -Uz "$_private_functions"/*(.:t) 2>/dev/null
fi
unset _private_functions

# History file in the cloud-synced tree for cross-machine sync (must be after
# antigen/oh-my-zsh). Uses device-specific file when ~/.device_id exists.
if [[ -n "$_device_id" ]]; then
  _histfile="$HOME/.dotfiles-private/zsh_history/.zsh_history.${_device_id}"
  if [[ -f "$_histfile" ]]; then
    export HISTFILE="$_histfile"
  else
    echo "Warning: Device history file not found: $_histfile"
  fi
  unset _histfile
elif [[ -f "$HOME/.dotfiles-private/zsh_history/.zsh_history" ]]; then
  export HISTFILE="$HOME/.dotfiles-private/zsh_history/.zsh_history"
else
  echo "Warning: ~/.dotfiles-private zsh_history not found, using default ~/.zsh_history"
fi

# we want to use buf from https://docs.buf.build
alias buf >/dev/null && unalias buf

# Initialize zoxide and ensure z command is not overridden by fz plugin
if command -v zoxide &>/dev/null; then
  eval "$(zoxide init zsh)"
  alias z >/dev/null 2>&1 && unalias z
fi

export NODE_REPL_HISTORY_FILE=~/.node_history

# do not beep on error
setopt no_beep

alias vim="nvim"
alias vi="nvim"
# cld is an autoloaded function (~/.zsh/functions/cld): cmux-aware claude launcher
# git-spice; shadows Ghostscript's gs in interactive shells
alias gs="git-spice"
[ -d "$HOME/.local/bin" ] && path=("$HOME/.local/bin" $path)
[ -d "$HOME/bin" ] && path=("$HOME/bin" $path)


export FZF_DEFAULT_OPTS='--preview "([[ -f {} ]] && bat --style=numbers --color=always --line-range :500 {}) || ([[ -d {} ]] && eza -T --git-ignore --icons --group-directories-first -la {})"'
export FZF_DEFAULT_COMMAND='fd --type f --strip-cwd-prefix --hidden --follow'
export FZF_CTRL_T_COMMAND="$FZF_DEFAULT_COMMAND"
export FZF_CTRL_R_OPTS="--preview ''"

# Private config sourced after everything else
_source_hierarchy "$HOME/.zshrc.after" "$_device_id"

# Cleanup
unset _device_id
unset -f _source_hierarchy

enable_zprof && zprof
unset -f enable_zprof


# https://buildpacks.io/docs/tools/pack/
if type pack >/dev/null 2>&1; then
. $(pack completion --shell zsh)
fi

# To customize prompt, run `p10k configure` or edit ~/.p10k.zsh.
# Use a lean config for SSH sessions (e.g., Terminus/mosh)
if [[ -n "$SSH_CONNECTION" ]] && [[ -f ~/.p10k-ssh.zsh ]]; then
  source ~/.p10k-ssh.zsh
else
  [[ ! -f ~/.p10k.zsh ]] || source ~/.p10k.zsh
fi

[ -d "$HOME/.yarn/bin" ] && path=("$HOME/.yarn/bin" $path)
[ -d "$HOME/.config/yarn/global/node_modules/.bin" ] && path=("$HOME/.config/yarn/global/node_modules/.bin" $path)

[ -f ~/.fzf.zsh ] && source ~/.fzf.zsh

# (Docker Desktop init + Homebrew aws_completer moved to ~/.zshrc.after.mac)

[ -f $HOME/.cargo/env ] && . "$HOME/.cargo/env"

# Cache brew prefix to avoid repeated subprocess calls
_brew_prefix="${HOMEBREW_PREFIX:-/opt/homebrew}"

# https://github.com/eza-community/eza/blob/main/INSTALL.md#for-zsh-with-homebrew
if type brew &>/dev/null; then
  fpath=("$_brew_prefix/share/zsh/site-functions" $fpath)
fi


# alias for eza
alias ls='eza --color=always --group-directories-first --icons=always'
alias ll='eza -la --icons --octal-permissions --group-directories-first'
alias l='eza -bGF --header --git --color=always --group-directories-first --icons'
# alias llm='eza -lbGd --header --git --sort=modified --color=always --group-directories-first --icons'
alias la='eza --long --all --group --group-directories-first'
alias lx='eza -lbhHigUmuSa@ --time-style=long-iso --git --color-scale --color=always --group-directories-first --icons'
alias tree='ll --tree --level=2'

alias lS='eza -1 --color=always --group-directories-first --icons=always'
alias lt='eza --tree --level=2 --color=always --group-directories-first --icons=always'
alias l.="eza -a | grep -E '^\.'"

# source: https://github.com/astral-sh/uv/issues/8432
# Fix completions for uv run to autocomplete .py files
_uv_run_mod() {
    if [[ "$words[2]" == "run" && "$words[CURRENT]" != -* ]]; then
        _arguments '*:filename:_files -g "*.py"'
    else
        _uv "$@"
    fi
}
compdef _uv_run_mod uv

# Auto-activate venv when entering project directories
autoload -U add-zsh-hook
add-zsh-hook chpwd load-local-venv
load-local-venv  # Load for current session

# bun completions
[ -s "$HOME/.bun/_bun" ] && source "$HOME/.bun/_bun"

# bun
export BUN_INSTALL="$HOME/.bun"
[ -d "$BUN_INSTALL/bin" ] && path=("$BUN_INSTALL/bin" $path)
command -v just &>/dev/null && eval "$(just --completions zsh)"

# Docker CLI completions
[ -d "$HOME/.docker/completions" ] && fpath=("$HOME/.docker/completions" $fpath)

# Consolidated compinit — called once after all fpath modifications
autoload -Uz compinit
compinit -C

[ -f $HOME/.claude/local/claude ] && path=("$HOME/.claude/local" $path)

# go - add GOPATH/bin to PATH if go is installed
if command -v go &>/dev/null; then
  _gobin="${GOPATH:-$HOME/go}/bin"
  [ -d "$_gobin" ] && path=("$_gobin" $path)
  unset _gobin
fi

# pnpm
if is_macos; then
  export PNPM_HOME="$HOME/Library/pnpm"
else
  export PNPM_HOME="$HOME/.local/share/pnpm"
fi
if [ -d "$PNPM_HOME" ]; then
  case ":$PATH:" in
    *":$PNPM_HOME:"*) ;;
    *) path=("$PNPM_HOME" $path) ;;
  esac
fi
# pnpm end

# Added by LM Studio CLI (lms)
[ -d "$HOME/.lmstudio/bin" ] && path=($path "$HOME/.lmstudio/bin")
# End of LM Studio CLI section

# (Neovim macOS-nightly path moved to ~/.zshrc.after.mac)

# Function to get tmux session names
function _tmux_sessions_complete() {
  local -a sessions
  echo wtf
  # Get session names from tmux and clean up the output
  sessions=( "${(@f)$(tmux list-sessions -F '#{session_name}' 2>/dev/null)}" )
  _describe 'sessions' sessions
}

# Assign the completion function to 'tmux attach -t'
compdef _tmux_sessions_complete 'tmux attach -t'

zle     -N             sesh-sessions
bindkey -M emacs '\es' sesh-sessions
bindkey -M vicmd '\es' sesh-sessions
bindkey -M viins '\es' sesh-sessions

command -v atuin &>/dev/null && eval "$(atuin init zsh)"

# seshc alias - connect to sesh session with fzf
if type sesh &>/dev/null; then
  alias seshc='sesh connect $(sesh list | fzf)'
fi

# updates PATH for the Google Cloud SDK (Homebrew installation)
[ -f "$_brew_prefix/share/google-cloud-sdk/path.zsh.inc" ] && . "$_brew_prefix/share/google-cloud-sdk/path.zsh.inc"

# enables shell command completion for gcloud (Homebrew installation).
[ -f "$_brew_prefix/share/google-cloud-sdk/completion.zsh.inc" ] && . "$_brew_prefix/share/google-cloud-sdk/completion.zsh.inc"

# mise (version manager)
command -v mise &>/dev/null && eval "$(mise activate zsh)"

# omnara
export OMNARA_INSTALL="$HOME/.omnara"
[ -d "$OMNARA_INSTALL/bin" ] && path=("$OMNARA_INSTALL/bin" $path)

unset _brew_prefix

# (GNU coreutils gtimeout alias moved to ~/.zshrc.after.mac)

# dcg: warn if hook was silently removed from Claude Code settings
if command -v dcg &>/dev/null && command -v jq &>/dev/null; then
  (
    dcg_claude_dir="${CLAUDE_CONFIG_DIR:-$HOME/.claude}"
    case "$dcg_claude_dir" in
      "~") dcg_claude_dir="$HOME" ;;
      "~/"*) dcg_claude_dir="$HOME/${dcg_claude_dir#"~/"}" ;;
    esac
    case "$dcg_claude_dir" in
      /*) ;;
      *) dcg_claude_dir="$PWD/$dcg_claude_dir" ;;
    esac
    dcg_claude_settings="${dcg_claude_dir%/}/settings.json"
    if { [ -n "${CLAUDE_CONFIG_DIR:-}" ] || [ -f "$dcg_claude_settings" ]; } && \
       { [ ! -f "$dcg_claude_settings" ] || \
         ! jq -e '.hooks.PreToolUse[]? | select(.hooks[]?.command | test("dcg\"?$"))' \
           "$dcg_claude_settings" &>/dev/null; }; then
      printf '\033[1;33m[dcg] Hook missing from %s — run: dcg install\033[0m\n' "$dcg_claude_settings"
    fi
  )
fi

export PATH="$HOME/.bun/bin:$PATH"  # coder-devbox-bootstrap:bun-path

# Added by LM Studio CLI (lms)
[ -d $HOME/.lmstudio ] && export PATH="$PATH:$HOME/.lmstudio/bin"
# End of LM Studio CLI section

# git-ai (setup_coding_tools strips the absolute-path line its installer appends)
export PATH="$HOME/.git-ai/bin:$PATH"
# The following lines have been added by Docker Desktop to enable Docker CLI completions.
fpath=(/Users/josh/.docker/completions $fpath)
autoload -Uz compinit
compinit
# End of Docker CLI completions

# >>> grok installer >>>
export PATH="$HOME/.grok/bin:$PATH"
fpath=(~/.grok/completions/zsh $fpath)
autoload -Uz compinit && compinit -C
# <<< grok installer <<<

# Vite+ bin (https://viteplus.dev)
[ -f "$HOME/.config/vite-plus/env" ] && . "$HOME/.config/vite-plus/env"
