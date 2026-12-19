# Enable Powerlevel10k instant prompt. Should stay close to the top of ~/.zshrc.
# Initialization code that may require console input (password prompts, [y/n]
# confirmations, etc.) must go above this block; everything else may go below.
if [[ -r "${XDG_CACHE_HOME:-$HOME/.cache}/p10k-instant-prompt-${(%):-%n}.zsh" ]]; then
  source "${XDG_CACHE_HOME:-$HOME/.cache}/p10k-instant-prompt-${(%):-%n}.zsh"
fi

# If you come from bash you might have to change your $PATH.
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

# Path to your Oh My Zsh installation.
export ZSH="$HOME/.oh-my-zsh"

# Set name of the theme to load --- if set to "random", it will
# load a random theme each time Oh My Zsh is loaded, in which case,
# to know which specific one was loaded, run: echo $RANDOM_THEME
# See https://github.com/ohmyzsh/ohmyzsh/wiki/Themes
ZSH_THEME="powerlevel10k/powerlevel10k"

# Set list of themes to pick from when loading at random
# Setting this variable when ZSH_THEME=random will cause zsh to load
# a theme from this variable instead of looking in $ZSH/themes/
# If set to an empty array, this variable will have no effect.
# ZSH_THEME_RANDOM_CANDIDATES=( "robbyrussell" "agnoster" )

# Uncomment the following line to use case-sensitive completion.
# CASE_SENSITIVE="true"

# Uncomment the following line to use hyphen-insensitive completion.
# Case-sensitive completion must be off. _ and - will be interchangeable.
# HYPHEN_INSENSITIVE="true"

# Uncomment one of the following lines to change the auto-update behavior
# zstyle ':omz:update' mode disabled  # disable automatic updates
# zstyle ':omz:update' mode auto      # update automatically without asking
# zstyle ':omz:update' mode reminder  # just remind me to update when it's time

# Uncomment the following line to change how often to auto-update (in days).
# zstyle ':omz:update' frequency 13

# Uncomment the following line if pasting URLs and other text is messed up.
# DISABLE_MAGIC_FUNCTIONS="true"

# Uncomment the following line to disable colors in ls.
# DISABLE_LS_COLORS="true"

# Uncomment the following line to disable auto-setting terminal title.
# DISABLE_AUTO_TITLE="true"

# Uncomment the following line to enable command auto-correction.
# ENABLE_CORRECTION="true"

# Uncomment the following line to display red dots whilst waiting for completion.
# You can also set it to another string to have that shown instead of the default red dots.
# e.g. COMPLETION_WAITING_DOTS="%F{yellow}waiting...%f"
# Caution: this setting can cause issues with multiline prompts in zsh < 5.7.1 (see #5765)
# COMPLETION_WAITING_DOTS="true"

# Uncomment the following line if you want to disable marking untracked files
# under VCS as dirty. This makes repository status check for large repositories
# much, much faster.
# DISABLE_UNTRACKED_FILES_DIRTY="true"

# Uncomment the following line if you want to change the command execution time
# stamp shown in the history command output.
# You can set one of the optional three formats:
# "mm/dd/yyyy"|"dd.mm.yyyy"|"yyyy-mm-dd"
# or set a custom format using the strftime function format specifications,
# see 'man strftime' for details.
# HIST_STAMPS="mm/dd/yyyy"

# Would you like to use another custom folder than $ZSH/custom?
# ZSH_CUSTOM=/path/to/new-custom-folder

# Which plugins would you like to load?
# Standard plugins can be found in $ZSH/plugins/
# Custom plugins may be added to $ZSH_CUSTOM/plugins/
# Example format: plugins=(rails git textmate ruby lighthouse)
# Add wisely, as too many plugins slow down shell startup.
plugins=(git zsh-autosuggestions zsh-syntax-highlighting web-search)

source $ZSH/oh-my-zsh.sh

# User configuration

# export MANPATH="/usr/local/man:$MANPATH"

# You may need to manually set your language environment
# export LANG=en_US.UTF-8

# Preferred editor for local and remote sessions
# if [[ -n $SSH_CONNECTION ]]; then
#   export EDITOR='vim'
# else
#   export EDITOR='nvim'
# fi

# Compilation flags
# export ARCHFLAGS="-arch $(uname -m)"

# Set personal aliases, overriding those provided by Oh My Zsh libs,
# plugins, and themes. Aliases can be placed here, though Oh My Zsh
# users are encouraged to define aliases within a top-level file in
# the $ZSH_CUSTOM folder, with .zsh extension. Examples:
# - $ZSH_CUSTOM/aliases.zsh
# - $ZSH_CUSTOM/macos.zsh
# For a full list of active aliases, run `alias`.
#
# Example aliases
# alias zshconfig="mate ~/.zshrc"
# alias ohmyzsh="mate ~/.oh-my-zsh"

# To customize prompt, run `p10k configure` or edit ~/.p10k.zsh.
[[ ! -f ~/.p10k.zsh ]] || source ~/.p10k.zsh
export PATH="$HOME/Library/Python/3.9/bin:$PATH"
export PATH="$(python3.11 -m site --user-base)/bin:$PATH"

# bun completions
[ -s "$HOME/.bun/_bun" ] && source "$HOME/.bun/_bun"

# bun
export BUN_INSTALL="$HOME/.bun"
export PATH="$BUN_INSTALL/bin:$PATH"

# zoxide — smarter cd
eval "$(zoxide init zsh)"

# --- Noah remote dev DX ---
# Lightweight VPS comfort helpers. Herdr is the agent/session cockpit;
# tmux aliases kept below as fallback only.
export EDITOR="${EDITOR:-micro}"

# Pi credential profiles. The optional local slug stays outside this public
# repo; e.g. DOTFILES_PI_WORK_PROFILE_SLUG=clientx creates `pi-clientx`.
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

# Herdr — agent cockpit
alias hd='herdr'                    # launch/attach the persistent session
alias hds='herdr status'            # client + server status
alias hda='herdr agent list'        # detected agent sessions
alias hdp='herdr pane list'         # panes in current session
alias hdw='herdr workspace list'    # workspaces

# Hunk — diff review TUI (git pager stays delta; hunk is explicit)
alias hk='hunk'                                # CLI/help entrypoint
alias hkd='hunk diff'                          # open interactive working-tree diff
alias hkr='hunk session review --repo .'        # inspect live review session for this repo
alias hkl='hunk session comment list --repo .'  # list review comments for this repo
alias hka='hunk session comment apply --repo . --stdin' # apply JSON-batch comments

# tmux — fallback only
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
# --- end Noah remote dev DX ---

# Machine-local shell config. Untracked on purpose — keep private hostnames,
# session names, and per-machine aliases here, not in this repo.
[ -f ~/.zshrc.local ] && source ~/.zshrc.local
