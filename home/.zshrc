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

# Tools like atuin print the same init code every time. Keep it in a file so a new
# shell reads it instead of starting the tool; it's regenerated when the tool's
# resolved path or mtime changes. Sets REPLY to the file. The caller sources it, so
# that `typeset` in the init code stays global.
# Usage: _init_cache <tool> <command> [args...] && source "$REPLY"
zmodload -F zsh/stat b:zstat
_init_cache() {
  local bin name="$1" key line
  local -a mtime
  shift
  # Not $commands: that lists every PATH folder again after each PATH change
  bin="${name:c}"
  [[ "$bin" == /* ]] || return 1
  zstat -A mtime +mtime "$bin" || return 1
  # A function's body is part of the key, so editing it regenerates the file
  key="# ${bin:A} $mtime $* ${${functions[$1]:-}//$'\n'/ }"
  REPLY="${XDG_CACHE_HOME:-$HOME/.cache}/zsh-init/$name.zsh"
  [[ -r "$REPLY" ]] && IFS= read -r line < "$REPLY" && [[ "$line" == "$key" ]] && return 0

  local tmp="$REPLY.$$"
  mkdir -p "${REPLY:h}"
  if { print -r -- "$key" && "$@" } > "$tmp" 2>/dev/null; then
    zcompile -U "$tmp"
    mv -f "$tmp" "$REPLY" && mv -f "$tmp.zwc" "$REPLY.zwc"
    return 0
  fi
  rm -f "$tmp" "$tmp.zwc"
  return 1
}

# direnv export: Silently set up environment vars BEFORE instant prompt (no console output)
# This is needed to prevent "direnv: unloading" messages during instant prompt
# Only when there's something to load or unload: an .envrc here or above, or an
# environment inherited from the parent shell.
_has_envrc() {
  local dir="$PWD"
  while true; do
    [[ -e "$dir/.envrc" || -e "$dir/.env" ]] && return 0
    [[ "$dir" == / ]] && return 1
    dir="${dir:h}"
  done
}
if (( ${+commands[direnv]} )) && { [[ -n "$DIRENV_DIFF" ]] || _has_envrc }; then
  emulate zsh -c "$(direnv export zsh)"
fi
unset -f _has_envrc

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

# zsh-syntax-highlighting draws comments in fg=black, which matches the
# background in dark themes and hides them; a fixed 256-color gray stays
# readable whatever palette the terminal uses.
typeset -gA ZSH_HIGHLIGHT_STYLES
ZSH_HIGHLIGHT_STYLES[comment]='fg=244'

# Antidote plugin manager (Homebrew on macOS / linuxbrew on Linux, or a clone in
# ~/.antidote on Arch, made by setup_zsh). Guarded so a box without antidote
# doesn't abort the whole shell on `source`.
_antidote="${HOMEBREW_PREFIX:-/opt/homebrew}/opt/antidote/share/antidote/antidote.zsh"
[[ -f "$_antidote" ]] || _antidote="$HOME/.antidote/antidote.zsh"
# `antidote load` only sources this generated file once it's up to date, so skip
# antidote itself until something calls it.
_plugins="${ZDOTDIR:-$HOME}/.zsh_plugins"
# Otherwise the omz brew plugin runs `brew --prefix` to find it.
if [[ -z "$HOMEBREW_PREFIX" && -x /opt/homebrew/bin/brew ]]; then
  export HOMEBREW_PREFIX=/opt/homebrew
fi
# What the oh-my-zsh plugins expect to be set up before they load (formerly the
# getantidote/use-omz plugin, which started a subprocess for every compdef call)
_antidote_home="${ANTIDOTE_HOME:-${XDG_CACHE_HOME:-$HOME/.cache}/antidote}"
is_macos && _antidote_home="${ANTIDOTE_HOME:-$HOME/Library/Caches/antidote}"
_omz=("$_antidote_home"/{github.com/ohmyzsh/ohmyzsh,https-COLON--SLASH--SLASH-github.com-SLASH-ohmyzsh-SLASH-ohmyzsh}(/N))
if (( ! $#_omz )) && [[ -f "$_antidote" ]]; then
  # First shell on this machine, or the plugin folder was cleared: the plugins below
  # need the path before they load, and the generated file has to clone them again
  rm -f "$_plugins.zsh"
  source "$_antidote"
  antidote bundle 'ohmyzsh/ohmyzsh kind:clone' >/dev/null
  _omz=("$(antidote path ohmyzsh/ohmyzsh)")
fi
[[ -d "$ZSH" ]] || export ZSH="$_omz[1]"
: ${ZSH_CUSTOM:=$ZSH/custom} ${ZSH_CACHE_DIR:=${XDG_CACHE_HOME:-$HOME/.cache}/zsh}
[[ -d "$ZSH_CACHE_DIR/completions" ]] || mkdir -p "$ZSH_CACHE_DIR/completions"
typeset -gU fpath
fpath=("$ZSH_CACHE_DIR/completions" $fpath)
autoload -Uz is-at-least colors add-zsh-hook && colors
zstyle ':omz:alpha:lib:git' async-prompt no
[[ -r "$ZSH/tools/check_for_upgrade.sh" ]] && source "$ZSH/tools/check_for_upgrade.sh"
unset _antidote_home _omz

# Completions are set up once, just before the first prompt, when fpath is final.
# Until then compdef calls are queued and compinit does nothing, so the compinit
# lines that installers append to this file cost nothing.
_compdef_queue=()
compdef() { _compdef_queue+=("${(j: :)${(q)@}}") }
compinit() { : }
_compinit_once() {
  add-zsh-hook -d precmd _compinit_once
  unset -f compinit compdef
  autoload -Uz compinit
  local dump="${ZDOTDIR:-$HOME}/.zcompdump" dir stale= args
  # The dump is current while fpath is the same and none of its folders changed.
  if [[ -r "$dump" && -r "$dump.fpath" && "$(<"$dump.fpath")" == "$fpath" ]]; then
    for dir in $fpath; do
      [[ "$dir" -nt "$dump" ]] && { stale=1; break }
    done
  else
    stale=1
  fi
  if [[ -z "$stale" ]]; then
    compinit -C -d "$dump"
  else
    # Build under another name so shells starting now never read a partial dump.
    local tmp="$dump.$$"
    compinit -d "$tmp"
    if [[ -s "$tmp" ]]; then
      zcompile -U "$tmp"
      mv -f "$tmp" "$dump"
      mv -f "$tmp.zwc" "$dump.zwc"
      print -r -- "$fpath" > "$dump.fpath"
    fi
  fi
  for args in "$_compdef_queue[@]"; do
    compdef "${(@Q)${(z)args}}"
  done
  unset _compdef_queue
}
add-zsh-hook precmd _compinit_once

# p10k runs `who` to spot SSH sessions that lost SSH_CONNECTION through su or sudo.
# On a Mac, go by the SSH variables alone.
if is_macos; then
  typeset -gix P9K_SSH=$(( ${+SSH_CONNECTION} || ${+SSH_CLIENT} || ${+SSH_TTY} ))
  typeset -gx _P9K_SSH_TTY="$TTY"
fi

# The omz git plugin asks for git's version, which on macOS starts xcrun every time.
# Answer from the cache while the plugins load.
if _init_cache git git version; then
  _git_version="${"$(<"$REPLY")"##*$'\n'}"
  git() { if [[ "$*" == version ]]; then print -r -- "$_git_version"; else command git "$@"; fi }
fi

if [[ -f "$_antidote" ]]; then
  if [[ "$_plugins.zsh" -nt "$_plugins.txt" && "$_plugins.zsh" -nt "$_antidote" ]]; then
    source "$_plugins.zsh"
    fpath+=("${_antidote:A:h}/functions")
    functions[antidote]="unfunction antidote; source ${(q)_antidote}; antidote \"\$@\""
  else
    source "$_antidote"
    antidote load
    # An unchanged plugin list keeps the old mtime, which would land here every time.
    [[ -f "$_plugins.zsh" ]] && touch "$_plugins.zsh"
  fi

  # Conditional node.js plugins (set ANTIGEN_BUNDLE_NODE=y in dotfiles-config)
  if is_node_enabled; then
    antidote bundle lukechilds/zsh-better-npm-completion
    antidote bundle g-plane/zsh-yarn-autocompletions
  fi
fi
unset _antidote _plugins _git_version
unset -f git 2>/dev/null

# Shell options, history and keys (formerly the zap-zsh/supercharge plugin, which
# also ran compinit and uname in every shell)
zmodload zsh/complist
zstyle ':completion:*' menu yes select
zstyle ':completion:*' matcher-list '' 'm:{a-zA-Z}={A-Za-z}' 'r:|=*' 'l:|=* r:|=*'
zle_highlight=('paste:none')
setopt AUTO_CD GLOB_DOTS NOMATCH MENU_COMPLETE EXTENDED_GLOB INTERACTIVE_COMMENTS APPEND_HISTORY
HISTFILE="${ZDOTDIR:-$HOME}/.zsh_history"
HISTSIZE=50000
SAVEHIST=50000
setopt BANG_HIST EXTENDED_HISTORY HIST_EXPIRE_DUPS_FIRST HIST_IGNORE_DUPS HIST_IGNORE_ALL_DUPS \
  HIST_FIND_NO_DUPS HIST_IGNORE_SPACE HIST_SAVE_NO_DUPS HIST_REDUCE_BLANKS HIST_VERIFY
autoload -U up-line-or-beginning-search down-line-or-beginning-search
zle -N up-line-or-beginning-search
zle -N down-line-or-beginning-search
bindkey -s '^x' '^usource $ZSHRC\n'
bindkey -M menuselect '?' history-incremental-search-forward
bindkey -M menuselect '/' history-incremental-search-backward
bindkey '^H' backward-kill-word # Ctrl + Backspace to delete a whole word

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
if _init_cache zoxide zoxide init zsh; then
  source "$REPLY"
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

if _init_cache fzf fzf --zsh; then
  source "$REPLY"
elif [ -f ~/.fzf.zsh ]; then
  source ~/.fzf.zsh
else
  # fzf before 0.48 has no --zsh; Linux packages ship the same code as files
  for _fzf_dir in /usr/share/fzf /usr/share/doc/fzf/examples; do
    [[ -r "$_fzf_dir/key-bindings.zsh" ]] || continue
    source "$_fzf_dir/key-bindings.zsh"
    [[ -r "$_fzf_dir/completion.zsh" ]] && source "$_fzf_dir/completion.zsh"
    break
  done
  unset _fzf_dir
fi

# (Docker Desktop init moved to ~/.zshrc.after.mac)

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
# just's packages ship a _just completion; only generate one where it's missing
_just_completion=($^fpath/_just(N))
(( $#_just_completion )) || { _init_cache just just --completions zsh && source "$REPLY" }
unset _just_completion

# Docker CLI completions
[ -d "$HOME/.docker/completions" ] && fpath=("$HOME/.docker/completions" $fpath)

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

if _init_cache atuin atuin init zsh; then
  if [[ -z "$ATUIN_SESSION" || "$ATUIN_SHLVL" != "$SHLVL" ]]; then
    # The session id (a UUIDv7: milliseconds, then random digits) that atuin's init
    # would start `atuin uuid` for
    zmodload zsh/datetime
    printf -v ATUIN_SESSION '%012x7%03x%04x%04x%04x%04x' ${${EPOCHREALTIME/./}[1,13]} \
      $((RANDOM & 0xfff)) $((RANDOM & 0x3fff | 0x8000)) $((RANDOM << 1 ^ $$ & 0xffff)) \
      $((RANDOM << 1 ^ RANDOM)) $((RANDOM << 1 ^ RANDOM))
    export ATUIN_SESSION ATUIN_SHLVL="$SHLVL"
  fi
  source "$REPLY"
fi

# seshc alias - connect to sesh session with fzf
if type sesh &>/dev/null; then
  alias seshc='sesh connect $(sesh list | fzf)'
fi

# updates PATH for the Google Cloud SDK (Homebrew installation)
[ -f "$_brew_prefix/share/google-cloud-sdk/path.zsh.inc" ] && . "$_brew_prefix/share/google-cloud-sdk/path.zsh.inc"

# enables shell command completion for gcloud (Homebrew installation).
[ -f "$_brew_prefix/share/google-cloud-sdk/completion.zsh.inc" ] && . "$_brew_prefix/share/google-cloud-sdk/completion.zsh.inc"

# mise (version manager)
# Activation without its last step, which loads the current directory's environment
_mise_init() {
  setopt localoptions pipefail
  # Copy the existing not-found handler without `$(declare -f ...)` subprocesses
  local no_forks='s/^ *\[ -n "$(declare -f \(command_not_found_handler\))" \] && eval .*/(( $+functions[\1] )) \&\& functions -c \1 _\1/'
  mise activate zsh | sed -e '/^_mise_hook$/d' -e "$no_forks"
}
if [[ -n "$__MISE_DIFF" ]]; then
  # Started from a shell where mise was active: its activation code has to undo that
  # environment first, so it depends on this shell.
  command -v mise &>/dev/null && eval "$(_mise_init)"
elif _init_cache mise _mise_init; then
  source "$REPLY"
fi
# precmd loads this directory's environment before the first prompt; a
# `zsh -ic <command>` has no prompt, so it needs it now.
[[ -n "$ZSH_EXECUTION_STRING" ]] && (( $+functions[_mise_hook] )) && _mise_hook
unset -f _mise_init

# omnara
export OMNARA_INSTALL="$HOME/.omnara"
[ -d "$OMNARA_INSTALL/bin" ] && path=("$OMNARA_INSTALL/bin" $path)

unset _brew_prefix

# (GNU coreutils gtimeout alias moved to ~/.zshrc.after.mac)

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

# Vite+ bin (https://viteplus.dev). ~/.zshenv loaded the env file; this puts its bin
# folder back in front of the entries added above. Sourcing the file here would also
# run `vp` for its completions, so that waits for the first completion of vp.
if [ -f "$HOME/.config/vite-plus/env" ] && (( $+functions[vp] )); then
  _vp_bin="$HOME/.local/share/vite-plus/bin"
  _vp_fallback="$HOME/.local/share/vite-plus/fallback-bin"
  path=("$_vp_bin" ${${path:#$_vp_bin}:#$_vp_fallback} "$_vp_fallback")
  unset _vp_bin _vp_fallback
  _vp_load_completions() {
    . "$HOME/.config/vite-plus/env"
    unset -f _vp_load_completions
    ${=_comps[$service]}
  }
  compdef _vp_load_completions vp vpr
elif [ -f "$HOME/.config/vite-plus/env" ]; then
  . "$HOME/.config/vite-plus/env"
fi
[[ -f "$HOME/.config/omarchy/themes/afterburn/extras/afterburn-fail.zsh" ]] && source "$HOME/.config/omarchy/themes/afterburn/extras/afterburn-fail.zsh"  # afterburn

# Compile what every shell sources, once the prompt is up. zsh ignores a .zwc that is
# older than its source, so an edited file is read as is until the next shell compiles it.
# -U keeps this shell's aliases out of the compiled code.
_zcompile_startup() {
  local file
  for file in ${ZDOTDIR:-$HOME}/{.zshrc,.zsh_plugins.zsh}(N) ~/.p10k.zsh(N) \
    "$ZSH"/lib/*.zsh(N) "$ZSH"/plugins/{brew,git}/*.plugin.zsh(N); do
    [[ "$file.zwc" -nt "$file" || ! -w "${file:h}" ]] && continue
    zcompile -U "$file.$$.zwc" "$file" && mv -f "$file.$$.zwc" "$file.zwc"
  done
  unset -f _zcompile_startup
}
(( $+functions[zsh-defer] )) && zsh-defer _zcompile_startup
unset REPLY
unset -f _init_cache
