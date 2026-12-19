if [[ -r "${XDG_CACHE_HOME:-$HOME/.cache}/p10k-instant-prompt-${(%):-%n}.zsh" ]]; then
  source "${XDG_CACHE_HOME:-$HOME/.cache}/p10k-instant-prompt-${(%):-%n}.zsh"
fi

export PATH=$HOME/bin:$HOME/.local/bin:/usr/local/bin:$PATH
for _brew_dir in \
  /opt/homebrew/bin \
  /opt/homebrew/sbin \
  /opt/homebrew/opt/postgresql@17/bin \
  /opt/homebrew/opt/postgresql@16/bin \
  /opt/homebrew/opt/libpq/bin \
  /usr/local/opt/postgresql@17/bin \
  /usr/local/opt/postgresql@16/bin \
  /usr/local/opt/libpq/bin; do
  [[ -d "$_brew_dir" ]] && case ":$PATH:" in
    *":$_brew_dir:"*) ;;
    *) export PATH="$_brew_dir:$PATH" ;;
  esac
done
unset _brew_dir

export ZSH="$HOME/.oh-my-zsh"

ZSH_THEME="powerlevel10k/powerlevel10k"

plugins=(git zsh-autosuggestions zsh-syntax-highlighting web-search)

source $ZSH/oh-my-zsh.sh

[[ ! -f ~/.p10k.zsh ]] || source ~/.p10k.zsh
export PATH="$HOME/Library/Python/3.9/bin:$PATH"
export PATH="$(python3.11 -m site --user-base)/bin:$PATH"

[ -s "$HOME/.bun/_bun" ] && source "$HOME/.bun/_bun"

export BUN_INSTALL="$HOME/.bun"
export PATH="$BUN_INSTALL/bin:$PATH"

eval "$(zoxide init zsh)"

export EDITOR="${EDITOR:-micro}"

_dotfiles_local_env="${DOTFILES_LOCAL_ENV:-${XDG_CONFIG_HOME:-$HOME/.config}/dotfiles/local.env}"
[[ -r "$_dotfiles_local_env" ]] && source "$_dotfiles_local_env"
: "${DOTFILES_PI_WORK_PROFILE_SLUG:=work}"
case "$DOTFILES_PI_WORK_PROFILE_SLUG" in
  ""|personal|*[!A-Za-z0-9_-]*) DOTFILES_PI_WORK_PROFILE_SLUG="work" ;;
esac
export DOTFILES_PI_WORK_PROFILE_SLUG

pi-personal() {
  PI_CODING_AGENT_DIR="$HOME/.pi/agent" command pi "$@"
}

pi-work() {
  PI_CODING_AGENT_DIR="$HOME/.pi/agent-$DOTFILES_PI_WORK_PROFILE_SLUG" command pi "$@"
}

if [[ "$DOTFILES_PI_WORK_PROFILE_SLUG" != "work" ]]; then
  alias "pi-$DOTFILES_PI_WORK_PROFILE_SLUG=pi-work"
fi
unset _dotfiles_local_env

alias e='micro'
alias lg='lazygit'
alias gs='git status --short'
alias gd='git diff'
alias gds='git diff --stat'

alias hd='herdr'                    # launch/attach the persistent session
alias hds='herdr status'            # client + server status
alias hda='herdr agent list'        # detected agent sessions
alias hdp='herdr pane list'         # panes in current session
alias hdw='herdr workspace list'    # workspaces

alias hk='hunk'                                # CLI/help entrypoint
alias hkd='hunk diff'                          # open interactive working-tree diff
alias hkr='hunk session review --repo .'        # inspect live review session for this repo
alias hkl='hunk session comment list --repo .'  # list review comments for this repo
alias hka='hunk session comment apply --repo . --stdin' # apply JSON-batch comments

alias ta='tmux attach -t'
alias tn='tmux new -s'
alias tls='tmux ls'

if command -v bat >/dev/null 2>&1; then
  alias b='bat --paging=never'
elif command -v batcat >/dev/null 2>&1; then
  alias b='batcat --paging=never'
fi

fe() {
  local file
  if command -v bat >/dev/null 2>&1; then
    file=$(fd --type f --hidden --exclude .git | fzf --preview 'bat --color=always --style=numbers --line-range=:200 {}')
  elif command -v batcat >/dev/null 2>&1; then
    file=$(fd --type f --hidden --exclude .git | fzf --preview 'batcat --color=always --style=numbers --line-range=:200 {}')
  else
    file=$(fd --type f --hidden --exclude .git | fzf)
  fi
  [ -n "$file" ] && ${EDITOR:-micro} "$file"
}

[ -f ~/.zshrc.local ] && source ~/.zshrc.local
