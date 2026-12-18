#!/usr/bin/env bash
set -uo pipefail

unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE GIT_CONFIG_PARAMETERS GIT_CONFIG_COUNT GIT_CONFIG \
  GIT_OBJECT_DIRECTORY GIT_ALTERNATE_OBJECT_DIRECTORIES GIT_COMMON_DIR GIT_NAMESPACE \
  GIT_IMPLICIT_WORK_TREE GIT_PREFIX GIT_SHALLOW_FILE GIT_GRAFT_FILE GIT_REPLACE_REF_BASE \
  GIT_NO_REPLACE_OBJECTS
export GIT_OPTIONAL_LOCKS=0 GIT_TERMINAL_PROMPT=0

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
DOT="$ROOT/dot"
# shellcheck source=lib/local-env.sh
. "$ROOT/scripts/lib/local-env.sh"
# shellcheck source=lib/pi-cli.sh
. "$ROOT/scripts/lib/pi-cli.sh"

usage() {
  cat <<'EOF'
Usage: ./dot update [--dry-run [--fetch]] [--yes] [--help]

Bring this machine up to date:
  Repos      fetch the tracked upstream branch from its verified remote, then
             fast-forward the public and private dotfiles repos to that commit
             (git merge --ff-only --no-overwrite-ignore). A repo that is dirty
             (including untracked files), detached, diverged, absent, or
             (private) not at a canonical path or not the expected companion
             remote is skipped with a warning — never stashed, reset, or
             forced — and the applies that depend on it are skipped too
  Pi CLI     pi update --self --no-approve (from $HOME), when pi is an
             absolute global npm install; runs before the checkouts are
             re-verified and does not depend on the repos. A failure is a
             warning: the Pi config version gate (at least the baseline's
             minimum) decides. Running Pi sessions keep the old version until
             restarted
  Pi config  ./dot pi config apply --apply, packages --apply, then check
             (needs both repos, and baseline files identical to the verified
             private commit). Apply is skipped, unless --yes, when it would
             replace or archive a live file that differs from the last
             successfully applied baseline (or that baseline did not manage),
             or restore a managed file deleted here: it may hold uncaptured
             local changes
  Rex        Mac only: ./dot rex config --apply, then --check (needs the public
             repo, plus the private one when a private overlay exists); files
             that differ need manual review (Leaf's managed block at the
             end of init.lua is machine-local, not a difference).
             ./dot rex install --check when installed

  --dry-run  Read-only: behind/ahead from the cached remote-tracking refs (no
             fetch), apply previews and read-only checks; never launches Pi
             (versions come from package.json); writes nothing to the repos, and
             keeps its own output in memory (the Rex config and leaf pi
             checks use a private temp directory, removed on exit)
  --fetch    With --dry-run: fetch the tracked upstream branch first, which
             updates only its remote-tracking ref (never branches or worktrees)
  -y, --yes  Apply the Pi baseline even over live files with local changes
             (apply backs up what it replaces), and apply even when a repo's
             freshness cannot be re-established in the updater hand-off
  -h, --help Show this help

Exit status is 1 if any step failed. Color is used only on a TTY and never
when NO_COLOR is set.
EOF
}

usage_error() { printf 'dot update: %s\n' "$1" >&2; usage >&2; exit 2; }

DRY_RUN=0 FETCH=0 YES=0 APPLY_PHASE=0
for arg in "$@"; do
  case "$arg" in
    -n|--dry-run) DRY_RUN=1 ;;
    --fetch) FETCH=1 ;;
    -y|--yes) YES=1 ;;
    --internal-apply-phase) APPLY_PHASE=1 ;;
    -h|--help) usage; exit 0 ;;
    *) usage_error "unknown argument: $arg" ;;
  esac
done
if [ "$APPLY_PHASE" = 1 ] && { [ "$DRY_RUN" = 1 ] || [ "$FETCH" = 1 ]; }; then
  usage_error "--internal-apply-phase cannot be combined with --dry-run or --fetch"
fi
[ "$FETCH" = 0 ] || [ "$DRY_RUN" = 1 ] || usage_error "--fetch only applies to --dry-run (a real update always fetches)"

if [ -t 1 ] && [ -z "${NO_COLOR+set}" ] && [ "${TERM:-}" != dumb ]; then
  C_OK=$'\033[32m' C_WARN=$'\033[33m' C_FAIL=$'\033[31m'
  C_DIM=$'\033[2m' C_BOLD=$'\033[1m' C_RESET=$'\033[0m'
else
  C_OK='' C_WARN='' C_FAIL='' C_DIM='' C_BOLD='' C_RESET=''
fi
N_OK=0 N_WARN=0 N_FAIL=0 N_SKIP=0
MAX_DETAIL_LINES=15

section() { printf '\n%s%s%s\n' "$C_BOLD" "$1" "$C_RESET"; }
STATUS_SMOKE_HINT="then in a Rex pane: ./dot rex status-smoke (checks Rex still shows Pi questions as blocked)"
say_ok()   { N_OK=$((N_OK+1));     printf '  %s✓%s %s\n' "$C_OK" "$C_RESET" "$1"; }
say_warn() { N_WARN=$((N_WARN+1)); printf '  %s!%s %s\n' "$C_WARN" "$C_RESET" "$1"; }
say_fail() { N_FAIL=$((N_FAIL+1)); printf '  %s✗%s %s\n' "$C_FAIL" "$C_RESET" "$1"; }
say_skip() { N_SKIP=$((N_SKIP+1)); printf '  %s- %s%s\n' "$C_DIM" "$1" "$C_RESET"; }
note()     { printf '  %s%s%s\n' "$C_DIM" "$1" "$C_RESET"; }

indent() {
  local lines total
  lines="$(cat)"
  [ -n "$lines" ] || return 0
  total="$(printf '%s\n' "$lines" | wc -l | tr -d ' ')"
  if [ "$total" -gt "$MAX_DETAIL_LINES" ]; then
    printf '    %s… %d earlier lines omitted%s\n' "$C_DIM" "$((total - MAX_DETAIL_LINES))" "$C_RESET"
    lines="$(printf '%s\n' "$lines" | tail -n "$MAX_DETAIL_LINES")"
  fi
  printf '%s\n' "$lines" | while IFS= read -r line; do
    printf '    %s%s%s\n' "$C_DIM" "$line" "$C_RESET"
  done
}

LOG=""
capture() { LOG="$("$@" 2>&1 < /dev/null)"; }
log_lines() { [ -z "$LOG" ] || printf '%s\n' "$LOG"; }

CHANGE_LINES='^(would |drift |stale |update |archive |install |npm install |Backups:|package drift|extension dependency drift)'

plural() { if [ "$1" = 1 ]; then printf '%s %s' "$1" "$2"; else printf '%s %ss' "$1" "$2"; fi; }

summary() {
  local pick="$1" line changes
  if [ -n "$pick" ]; then
    line="$(log_lines | grep -E -- "$pick" | tail -n 1)"
    [ -z "$line" ] || { printf '%s' "$line"; return; }
  fi
  changes="$(log_lines | grep -Ec -- "$CHANGE_LINES")"
  if [ "$changes" -gt 0 ]; then
    if [ "$DRY_RUN" = 1 ]; then plural "$changes" "pending change"; else plural "$changes" change; fi
  elif [ -n "$pick" ]; then
    log_lines | grep -v '^[[:space:]]*$' | tail -n 1
  else
    printf 'no changes'
  fi
}

run_step() {
  local label="$1" pick="$2" on_error="$3" hint="$4" rc=0 detail
  shift 4
  capture "$@" || rc=$?
  detail="$(summary "$pick")"
  if [ "$rc" -eq 0 ]; then
    say_ok "$label${detail:+ — $detail}"
    log_lines | grep -E -- "$CHANGE_LINES" | indent
  else
    "$on_error" "$label failed (exit $rc)${hint:+ — $hint}"
    log_lines | indent
  fi
  return "$rc"
}

remote_key() {
  local u="$1" rest authority
  u="${u%/}"; u="${u%.git}"; u="${u%/}"
  case "$u" in
    *://*)
      rest="${u#*://}"
      case "$rest" in */*) ;; *) rest="$rest/" ;; esac
      authority="${rest%%/*}"; authority="${authority##*@}"; authority="${authority%%:*}"
      printf '%s/%s\n' "$authority" "${rest#*/}" ;;
    /*|.*) printf '%s\n' "$u" ;;
    *:*) rest="${u#*@}"; printf '%s/%s\n' "${rest%%:*}" "${rest#*:}" ;;
    *) printf '%s\n' "$u" ;;
  esac
}

check_checkout() {
  local dir="$1" expect="$2" canonical top status merge url
  CK_SAY=say_warn CK_MSG="" CK_STATE=""
  case "$dir" in
    /*) ;;
    *) CK_STATE="bad path" CK_MSG="$dir is not an absolute path"; return 1 ;;
  esac
  if ! canonical="$(cd "$dir" 2>/dev/null && pwd -P)" || [ ! -e "$dir/.git" ]; then
    CK_STATE="not found" CK_MSG="not found (no git checkout at $dir)"; return 1
  fi
  if [ "$canonical" != "$dir" ]; then
    CK_STATE="bad path" CK_MSG="$dir is not a canonical path (resolves to $canonical)"; return 1
  fi
  if ! top="$(git -C "$dir" rev-parse --show-toplevel 2>/dev/null)" || [ "$top" != "$dir" ]; then
    CK_STATE="not a checkout root" CK_MSG="$dir is not the top of its git checkout"; return 1
  fi
  if ! CK_BRANCH="$(git -C "$dir" symbolic-ref -q --short HEAD)"; then
    CK_STATE="detached HEAD" CK_MSG="detached HEAD; check out a branch to update"; return 1
  fi
  if ! status="$(git -C "$dir" status --porcelain --untracked-files=normal 2>&1)"; then
    CK_SAY=say_fail CK_STATE="git status failed" CK_MSG="could not read git status; not updating"
    LOG="$status"; return 1
  fi
  if [ -n "$status" ]; then
    CK_STATE="uncommitted changes"
    CK_MSG="uncommitted or untracked changes on $CK_BRANCH; commit, stash, or remove them yourself"
    return 1
  fi
  CK_REMOTE="$(git -C "$dir" config --get "branch.$CK_BRANCH.remote" 2>/dev/null)" || CK_REMOTE=""
  merge="$(git -C "$dir" config --get "branch.$CK_BRANCH.merge" 2>/dev/null)" || merge=""
  case "$CK_REMOTE:$merge" in
    :*|.:*|*:) CK_STATE="no upstream" CK_MSG="$CK_BRANCH has no upstream branch on a remote"; return 1 ;;
  esac
  case "$merge" in
    refs/heads/?*) CK_SRC="${merge#refs/heads/}" ;;
    *) CK_STATE="no upstream" CK_MSG="$CK_BRANCH's upstream $merge is not a branch"; return 1 ;;
  esac
  CK_TRACK="refs/remotes/$CK_REMOTE/$CK_SRC"
  url="$(git -C "$dir" remote get-url "$CK_REMOTE" 2>/dev/null)" || url=""
  CK_KEY="$(remote_key "$url")"
  if [ -z "$url" ]; then
    CK_STATE="unexpected remote" CK_MSG="remote $CK_REMOTE has no URL"; return 1
  fi
  if [ -n "$expect" ] && [ "$CK_KEY" != "$expect" ]; then
    CK_STATE="unexpected remote"
    CK_MSG="$CK_REMOTE ($CK_KEY) is not the expected companion remote $expect; set DOTFILES_PRIVATE_REMOTE in local.env if that is intended"
    return 1
  fi
}

REPO_STATE="" REPO_COMMIT="" REPO_BEFORE="" REPO_KEY="" UPDATER_CHANGED=0 REPOS_BEHIND=0
repo_fail() { REPO_STATE="$2"; say_fail "$1: $3"; log_lines | indent; }

update_repo() {
  local label="$1" dir="$2" expect="${3:-}" sha counts ahead behind before after note="" upstream
  REPO_STATE="" REPO_COMMIT="" REPO_BEFORE="" REPO_KEY="" UPDATER_CHANGED=0
  if ! check_checkout "$dir" "$expect"; then
    REPO_STATE="$CK_STATE"
    if [ "$CK_SAY" = say_fail ]; then repo_fail "$label" "$CK_STATE" "$CK_MSG"
    else say_warn "$label: skipped — $CK_MSG"; fi
    return
  fi
  upstream="$CK_REMOTE/$CK_SRC"
  if [ "$DRY_RUN" = 0 ] || [ "$FETCH" = 1 ]; then
    if ! capture git -C "$dir" fetch --quiet --no-tags --no-recurse-submodules --no-prune \
      --no-auto-maintenance --refmap= "$CK_REMOTE" "+refs/heads/$CK_SRC:$CK_TRACK"; then
      repo_fail "$label" "fetch failed" "fetch failed"; return
    fi
  fi
  if ! sha="$(git -C "$dir" rev-parse --verify --quiet "$CK_TRACK^{commit}" 2>/dev/null)" || [ -z "$sha" ]; then
    if [ "$DRY_RUN" = 1 ] && [ "$FETCH" = 0 ]; then
      REPO_STATE="no cached upstream"
      say_warn "$label: skipped — no cached $CK_TRACK; rerun with --fetch"; return
    fi
    LOG=""; repo_fail "$label" "upstream unreadable" "could not resolve $CK_TRACK; not updating"; return
  fi
  if ! counts="$(git -C "$dir" rev-list --left-right --count "HEAD...$sha" 2>&1)"; then
    LOG="$counts"; repo_fail "$label" "rev-list failed" "could not count commits against $upstream; not updating"; return
  fi
  ahead="$(printf '%s' "$counts" | awk '{print $1}')"
  behind="$(printf '%s' "$counts" | awk '{print $2}')"
  case "$ahead:$behind" in
    *[!0-9:]*|:*|*:) LOG="$counts"; repo_fail "$label" "rev-list failed" "could not count commits against $upstream; not updating"; return ;;
  esac
  [ "$ahead" -eq 0 ] || note=", $(plural "$ahead" "local commit") not pushed"
  if [ "$ahead" -gt 0 ] && [ "$behind" -gt 0 ]; then
    REPO_STATE="diverged"
    say_warn "$label: skipped — diverged from $upstream ($ahead ahead, $behind behind); reconcile manually"
    return
  fi
  before="$(git -C "$dir" rev-parse HEAD)"
  REPO_BEFORE="$before"
  if [ "$behind" -eq 0 ]; then
    REPO_STATE=ok REPO_COMMIT="$before" REPO_KEY="$CK_KEY"
    say_ok "$label: up to date ($CK_BRANCH$note)"; return
  fi
  REPOS_BEHIND=$((REPOS_BEHIND + 1))
  if [ "$DRY_RUN" = 1 ]; then
    REPO_STATE=ok REPO_COMMIT="$before" REPO_KEY="$CK_KEY"
    say_ok "$label: $(plural "$behind" commit) behind $upstream — would fast-forward"
    git -C "$dir" log --oneline --no-decorate "HEAD..$sha" | indent
    return
  fi
  if ! capture git -C "$dir" merge --ff-only --no-overwrite-ignore --no-autostash --quiet "$sha"; then
    repo_fail "$label" "fast-forward refused" "fast-forward refused (nothing changed; see below)"; return
  fi
  after="$(git -C "$dir" rev-parse HEAD)"
  if [ "$after" != "$sha" ]; then
    LOG=""; repo_fail "$label" "fast-forward mismatch" "HEAD is not $upstream after fast-forward"; return
  fi
  if [ -n "$(git -C "$dir" diff --name-only "$before" "$after" -- scripts/update.sh dot 2>/dev/null)" ]; then
    UPDATER_CHANGED=1
  fi
  REPO_STATE=ok REPO_COMMIT="$after" REPO_KEY="$CK_KEY"
  say_ok "$label: fast-forwarded $(plural "$behind" commit) ($CK_BRANCH ${before:0:7}..${after:0:7})"
}

verify_repo() {
  local dir="$1" expect="$2" commit="$3" key="$4" head
  VERIFY_REASON=""
  case "$commit" in
    ''|*[!0-9a-f]*) VERIFY_REASON="no verified commit"; return 1 ;;
  esac
  if ! check_checkout "$dir" "$expect"; then VERIFY_REASON="$CK_STATE"; return 1; fi
  [ -n "$key" ] && [ "$CK_KEY" = "$key" ] || { VERIFY_REASON="remote changed"; return 1; }
  head="$(git -C "$dir" rev-parse --verify HEAD 2>/dev/null)" || head=""
  [ "$head" = "$commit" ] || { VERIFY_REASON="HEAD is not the verified commit"; return 1; }
}

verify_fresh() {
  local dir="$1" before="$2" track fetch_head fetched
  VERIFY_REASON=""
  case "$before" in
    ''|*[!0-9a-f]*) VERIFY_REASON="no recorded pre-update commit"; return 1 ;;
  esac
  if ! track="$(git -C "$dir" rev-parse --verify --quiet "$CK_TRACK^{commit}" 2>/dev/null)"; then
    VERIFY_REASON="no $CK_TRACK"; return 1
  fi
  fetch_head="$(git -C "$dir" rev-parse --path-format=absolute --git-path FETCH_HEAD 2>/dev/null)" || fetch_head=""
  fetched="$( { head -n 1 "$fetch_head" 2>/dev/null || true; } | cut -f 1)"
  [ -n "$fetched" ] && [ "$fetched" = "$track" ] \
    || { VERIFY_REASON="FETCH_HEAD does not record the fetched $CK_REMOTE/$CK_SRC"; return 1; }
  git -C "$dir" merge-base --is-ancestor "$track" HEAD 2>/dev/null \
    || { VERIFY_REASON="HEAD does not contain $CK_REMOTE/$CK_SRC"; return 1; }
  git -C "$dir" merge-base --is-ancestor "$before" HEAD 2>/dev/null \
    || { VERIFY_REASON="the pre-update commit is not an ancestor of HEAD"; return 1; }
}

tree_entries() {
  local commit="$1" rel="$2" listing
  listing="$(git -C "$PRIVATE" -c core.quotePath=false --literal-pathspecs \
    ls-tree -r --full-tree "$commit" -- "$rel" 2>/dev/null)" \
    || { echo "ERROR cannot be listed at the verified commit"; return 1; }
  [ -n "$listing" ] || { echo "ERROR is not tracked at the verified commit"; return 1; }
  printf '%s\n' "$listing" | while IFS= read -r line; do
    mode="${line%% *}" rest="${line#* }"; rest="${rest#* }"
    sha="${rest%%"$TAB"*}" name="${rest#*"$TAB"}"
    case "$mode" in
      100644|100755) printf '%s\t%s\n' "$name" "$sha" ;;
      160000) echo "ERROR contains a submodule ($name)"; exit 1 ;;
      *) echo "ERROR contains a non-regular entry ($name, mode $mode)"; exit 1 ;;
    esac
  done | LC_ALL=C sort
}
TAB="$(printf '\t')"
NL='
'

tree_problem() {
  local path="$1" what="$2" commit="$3" real rel expected actual names hashes first odd
  real="$(cd "$path" 2>/dev/null && pwd -P)" || { printf '%s %s is missing' "$what" "$path"; return; }
  [ "$real" = "$path" ] || { printf '%s %s is not a canonical path' "$what" "$path"; return; }
  case "$path/" in
    "$PRIVATE"/?*) ;;
    *) printf '%s %s is outside the private repo %s' "$what" "$path" "$PRIVATE"; return ;;
  esac
  rel="${path#"$PRIVATE"/}"
  if ! expected="$(tree_entries "$commit" "$rel")"; then
    printf '%s %s %s' "$what" "$path" "$(printf '%s\n' "$expected" | grep '^ERROR ' | head -n 1 | cut -c 7-)"
    return
  fi
  if ! odd="$(cd "$PRIVATE" && find "$rel" ! -type d ! -type f -print 2>/dev/null)"; then
    printf 'could not traverse %s %s' "$what" "$path"; return
  fi
  if [ -n "$odd" ]; then
    printf '%s %s contains a non-regular file (%s)' "$what" "$path" "$(printf '%s\n' "$odd" | head -n 1)"; return
  fi
  if ! names="$(cd "$PRIVATE" && find "$rel" -type f -print 2>/dev/null)"; then
    printf 'could not traverse %s %s' "$what" "$path"; return
  fi
  if [ -n "$(cd "$PRIVATE" && find "$rel" -name "*$NL*" -print 2>/dev/null | head -n 1)" ]; then
    printf '%s %s contains an unsupported file name' "$what" "$path"; return
  fi
  names="$(printf '%s\n' "$names" | LC_ALL=C sort)"
  hashes=""
  if [ -n "$names" ] && ! hashes="$(printf '%s\n' "$names" \
    | git -C "$PRIVATE" hash-object --no-filters --stdin-paths 2>/dev/null)"; then
    printf 'could not hash %s %s' "$what" "$path"; return
  fi
  actual="$(paste <(printf '%s\n' "$names") <(printf '%s\n' "$hashes") | LC_ALL=C sort)"
  if [ "$actual" != "$expected" ]; then
    first="$(LC_ALL=C comm -3 <(printf '%s\n' "$expected" | cut -f 1) <(printf '%s\n' "$actual" | cut -f 1) \
      | head -n 1 | sed "s/^$TAB//")"
    [ -n "$first" ] || first="$(LC_ALL=C comm -3 <(printf '%s\n' "$expected") <(printf '%s\n' "$actual") \
      | head -n 1 | sed "s/^$TAB//" | cut -f 1)"
    printf '%s %s differs from the verified commit (%s: modified, hidden by an index flag, extra, or missing)' \
      "$what" "$path" "$first"
  fi
}

dotfiles_load_config
SCAFFOLD="${DOTFILES_PI_SCAFFOLD_DIR:-}"
PRIVATE=""
[ -z "$SCAFFOLD" ] || PRIVATE="$(dirname "$SCAFFOLD")"

abs_from_home() {
  local p="$1" real
  [ -n "$p" ] || return 0
  case "$p" in /*) ;; *) p="$HOME/$p" ;; esac
  while [ "${#p}" -gt 1 ] && [ "${p%/}" != "$p" ]; do p="${p%/}"; done
  if real="$(cd "$p" 2>/dev/null && pwd -P)"; then p="$real"; fi
  printf '%s\n' "$p"
}
BUNDLE="${DOTFILES_PI_CONFIG_DIR:-}"
[ -n "$BUNDLE" ] || [ -z "$PRIVATE" ] || BUNDLE="$PRIVATE/pi-config"
BUNDLE="$(abs_from_home "$BUNDLE")"
OVERLAY="${DOTFILES_REX_OVERLAY_DIR:-}"
[ -n "$OVERLAY" ] || [ -z "$PRIVATE" ] || OVERLAY="$PRIVATE/rex"
OVERLAY="$(abs_from_home "$OVERLAY")"
OS="$(uname -s)"
has_baseline() { [ -n "$BUNDLE" ] && [ -f "$BUNDLE/manifest.json" ]; }

expected_private_key() {
  local public_url key
  if [ -n "${DOTFILES_PRIVATE_REMOTE:-}" ]; then remote_key "$DOTFILES_PRIVATE_REMOTE"; return; fi
  public_url="$(git -C "$ROOT" remote get-url origin 2>/dev/null)" || return 0
  [ -n "$public_url" ] || return 0
  key="$(remote_key "$public_url")"
  printf '%s/dotfiles-private\n' "${key%/*}"
}
PRIVATE_EXPECT="$(expected_private_key)"

in_home() { (cd "$HOME" && DOTFILES_LOCAL_ENV=/dev/null "$@"); }
pi_config() { in_home env DOTFILES_PI_CONFIG_DIR="$BUNDLE" "$DOT" pi config "$@"; }
rex_config() { in_home env DOTFILES_REX_OVERLAY_DIR="$OVERLAY" "$DOT" rex config "$@"; }

HANDOFF_OK=1
if [ "$APPLY_PHASE" = 1 ]; then
  PUBLIC_STATE="${DOT_UPDATE_PUBLIC:-}" PUBLIC_DIR="${DOT_UPDATE_PUBLIC_DIR:-}"
  PUBLIC_COMMIT="${DOT_UPDATE_PUBLIC_COMMIT:-}" PUBLIC_KEY="${DOT_UPDATE_PUBLIC_REMOTE:-}"
  PUBLIC_BEFORE="${DOT_UPDATE_PUBLIC_BEFORE:-}"
  PRIVATE_STATE="${DOT_UPDATE_PRIVATE:-}" PRIVATE_DIR="${DOT_UPDATE_PRIVATE_DIR:-}"
  PRIVATE_COMMIT="${DOT_UPDATE_PRIVATE_COMMIT:-}" PRIVATE_KEY="${DOT_UPDATE_PRIVATE_REMOTE:-}"
  PRIVATE_BEFORE="${DOT_UPDATE_PRIVATE_BEFORE:-}"
  counts="${DOT_UPDATE_COUNTS:-}"
  [ -n "$PUBLIC_STATE" ] && [ -n "$PRIVATE_STATE" ] || HANDOFF_OK=0
  [ "${DOT_UPDATE_BUNDLE-unset}" = "$BUNDLE" ] || HANDOFF_OK=0
  if [ "$PUBLIC_STATE" = ok ] && [ "$PUBLIC_DIR" != "$ROOT" ]; then
    PUBLIC_STATE="not verified: checkout path mismatch"
  fi
  if [ "$PRIVATE_STATE" = ok ] && { [ -z "$PRIVATE" ] || [ "$PRIVATE_DIR" != "$PRIVATE" ]; }; then
    PRIVATE_STATE="not verified: checkout path mismatch"
  fi
  set_counts() { [ "$#" = 4 ] && N_OK="$1" N_WARN="$2" N_FAIL="$3" N_SKIP="$4"; }
  case "$counts" in
    *[!0-9\ ]*|'') HANDOFF_OK=0 ;;
    *) # shellcheck disable=SC2086 # deliberately split "ok warn fail skip"
       set_counts $counts || HANDOFF_OK=0 ;;
  esac
  unset DOT_UPDATE_PUBLIC DOT_UPDATE_PUBLIC_DIR DOT_UPDATE_PUBLIC_COMMIT DOT_UPDATE_PUBLIC_REMOTE \
    DOT_UPDATE_PUBLIC_BEFORE DOT_UPDATE_PRIVATE DOT_UPDATE_PRIVATE_DIR DOT_UPDATE_PRIVATE_COMMIT \
    DOT_UPDATE_PRIVATE_REMOTE DOT_UPDATE_PRIVATE_BEFORE DOT_UPDATE_BUNDLE DOT_UPDATE_COUNTS
  if [ "$HANDOFF_OK" = 0 ]; then
    say_fail "updater hand-off state is missing or invalid; not applying anything"
    [ "$PUBLIC_STATE" != ok ] || PUBLIC_STATE="hand-off invalid"
    [ "$PRIVATE_STATE" != ok ] || PRIVATE_STATE="hand-off invalid"
  fi
else
  if [ "$DRY_RUN" = 1 ] && [ "$FETCH" = 1 ]; then mode=', dry run — fetch only, nothing applied'
  elif [ "$DRY_RUN" = 1 ]; then mode=', dry run — read-only, no fetch'
  else mode=''; fi
  printf '%sdot update%s %s(%s%s)%s\n' "$C_BOLD" "$C_RESET" "$C_DIM" "$OS" "$mode" "$C_RESET"

  section "Repos"
  update_repo dotfiles "$ROOT"
  PUBLIC_STATE="$REPO_STATE" PUBLIC_DIR="$ROOT" PUBLIC_COMMIT="$REPO_COMMIT" PUBLIC_KEY="$REPO_KEY"
  PUBLIC_BEFORE="$REPO_BEFORE" PUBLIC_UPDATER_CHANGED="$UPDATER_CHANGED"

  PRIVATE_DIR="$PRIVATE" PRIVATE_COMMIT="" PRIVATE_KEY="" PRIVATE_BEFORE=""
  if [ -z "$PRIVATE" ]; then
    PRIVATE_STATE="not configured"
    say_skip "dotfiles-private: not configured (DOTFILES_PI_SCAFFOLD_DIR unset in local.env)"
  elif [ -z "$PRIVATE_EXPECT" ]; then
    PRIVATE_STATE="unexpected remote"
    say_warn "dotfiles-private: skipped — cannot derive the expected companion remote (public repo has no origin); set DOTFILES_PRIVATE_REMOTE in local.env"
  else
    update_repo dotfiles-private "$PRIVATE" "$PRIVATE_EXPECT"
    PRIVATE_STATE="$REPO_STATE" PRIVATE_COMMIT="$REPO_COMMIT" PRIVATE_KEY="$REPO_KEY"
    PRIVATE_BEFORE="$REPO_BEFORE"
  fi
  if [ "$DRY_RUN" = 1 ] && [ "$FETCH" = 0 ]; then
    note "behind/ahead use cached remote-tracking refs; add --fetch to refresh them"
  fi
  if [ "$DRY_RUN" = 1 ] && [ "$REPOS_BEHIND" -gt 0 ]; then
    note "previews below use the current checkouts, before fast-forwarding"
  fi

  if [ "$DRY_RUN" = 0 ] && [ "$PUBLIC_STATE" = ok ] && [ "$PUBLIC_UPDATER_CHANGED" = 1 ]; then
    note "the updater changed; continuing with the new version"
    export DOT_UPDATE_PUBLIC="$PUBLIC_STATE" DOT_UPDATE_PUBLIC_DIR="$PUBLIC_DIR" \
      DOT_UPDATE_PUBLIC_COMMIT="$PUBLIC_COMMIT" DOT_UPDATE_PUBLIC_REMOTE="$PUBLIC_KEY" \
      DOT_UPDATE_PUBLIC_BEFORE="$PUBLIC_BEFORE" \
      DOT_UPDATE_PRIVATE="$PRIVATE_STATE" DOT_UPDATE_PRIVATE_DIR="$PRIVATE_DIR" \
      DOT_UPDATE_PRIVATE_COMMIT="$PRIVATE_COMMIT" DOT_UPDATE_PRIVATE_REMOTE="$PRIVATE_KEY" \
      DOT_UPDATE_PRIVATE_BEFORE="$PRIVATE_BEFORE" DOT_UPDATE_BUNDLE="$BUNDLE" \
      DOT_UPDATE_COUNTS="$N_OK $N_WARN $N_FAIL $N_SKIP"
    next=(--internal-apply-phase)
    [ "$YES" = 0 ] || next+=(--yes)
    exec "${BASH:-bash}" "$ROOT/scripts/update.sh" "${next[@]}"
  fi
fi

update_pi_cli() {
  local pi_path before="" after rc=0
  pi_path="$(command -v pi 2>/dev/null)" || pi_path=""
  if [ -z "$pi_path" ]; then
    say_skip "Pi CLI: not installed (./dot pi install)"; return
  fi
  pi_npm_version "$pi_path" || rc=$?
  case "$rc" in
    0) before="$PI_NPM_VERSION" ;;
    1) say_skip "Pi CLI: not updated — $PI_NPM_PROBLEM; ./dot pi install"; return ;;
    2) ;;
    *) say_warn "Pi CLI: not updated — $PI_NPM_PROBLEM"; return ;;
  esac
  if [ "$DRY_RUN" = 1 ]; then
    if [ -n "$before" ]; then say_skip "Pi CLI: $before installed; a real run runs pi update --self"
    else say_skip "Pi CLI: installed version unavailable ($PI_NPM_PROBLEM); the version gate could not be previewed"; fi
    return
  fi
  rc=0
  capture in_home "$pi_path" update --self --no-approve || rc=$?
  after=""
  if pi_npm_version "$pi_path"; then after="$PI_NPM_VERSION"; fi
  if [ "$rc" -ne 0 ]; then
    say_warn "Pi CLI update failed (exit $rc) — continuing; the Pi config version gate decides"
    log_lines | indent
  elif [ -z "$after" ]; then
    say_warn "Pi CLI: pi update --self ran, but the installed version is unavailable ($PI_NPM_PROBLEM)"
    log_lines | indent
  elif [ "$before" = "$after" ]; then
    if log_lines | grep -Eq 'is already up to date'; then
      say_ok "Pi CLI — $after (latest)"
    else
      say_warn "Pi CLI — $after unchanged; pi update --self did not confirm it is the latest"
      log_lines | indent
    fi
  else
    say_ok "Pi CLI — ${before:-unknown} → $after"
    note "running Pi sessions keep ${before:-the old version} until restarted"
    note "$STATUS_SMOKE_HINT"
  fi
}
section "Pi CLI"
if [ "$HANDOFF_OK" = 0 ]; then
  say_skip "Pi CLI: not updated (updater hand-off invalid)"
else
  update_pi_cli
fi

section "Pi config"
reverify() {  # reverify <label> <dir> <expected-key> <commit> <remote-key> <before>
  if ! verify_repo "$2" "$3" "$4" "$5"; then
    printf 'not verified: %s' "$VERIFY_REASON"; return
  fi
  [ "$DRY_RUN" = 0 ] || { printf ok; return; }
  if verify_fresh "$2" "$6"; then printf ok
  elif [ "$YES" = 1 ]; then printf 'unfresh: %s' "$VERIFY_REASON"
  else printf 'not verified: freshness not established: %s; --yes applies anyway' "$VERIFY_REASON"; fi
}
[ "$PUBLIC_STATE" != ok ] \
  || PUBLIC_STATE="$(reverify dotfiles "$ROOT" "" "$PUBLIC_COMMIT" "$PUBLIC_KEY" "$PUBLIC_BEFORE")"
[ "$PRIVATE_STATE" != ok ] || PRIVATE_STATE="$(reverify dotfiles-private "$PRIVATE" "$PRIVATE_EXPECT" \
  "$PRIVATE_COMMIT" "$PRIVATE_KEY" "$PRIVATE_BEFORE")"
case "$PUBLIC_STATE" in "unfresh: "*)
  say_warn "dotfiles: freshness not established (${PUBLIC_STATE#unfresh: }); applying because of --yes"
  PUBLIC_STATE=ok ;;
esac
case "$PRIVATE_STATE" in "unfresh: "*)
  say_warn "dotfiles-private: freshness not established (${PRIVATE_STATE#unfresh: }); applying because of --yes"
  PRIVATE_STATE=ok ;;
esac

repo_reason() {
  case "$2" in
    "not verified: "*) printf '%s not verified (%s)' "$1" "${2#not verified: }" ;;
    *) printf '%s not updated (%s)' "$1" "$2" ;;
  esac
}
gate_reason() {
  if [ "$PUBLIC_STATE" != ok ]; then repo_reason dotfiles "$PUBLIC_STATE"
  elif [ "$1" = 1 ] && [ "$PRIVATE_STATE" != ok ]; then repo_reason dotfiles-private "$PRIVATE_STATE"
  fi
}

REVIEW_HINT="review with ./dot pi config apply (preview) or, on the Mac, ./dot pi config capture; --yes applies anyway (with backups)"
APPLIED_STATE="$HOME/.local/state/dotfiles/pi-config-applied"
BUNDLE_REL="${BUNDLE#"$PRIVATE"/}"
PREVIOUS_DIR=""
cleanup_previous() { [ -z "$PREVIOUS_DIR" ] || rm -rf "$PREVIOUS_DIR"; }
trap cleanup_previous EXIT

applied_commit() {
  local line commit rel
  [ -f "$APPLIED_STATE" ] && [ ! -L "$APPLIED_STATE" ] || return 0
  line="$(head -n 1 "$APPLIED_STATE" 2>/dev/null)" || return 0
  commit="${line%%"$TAB"*}" rel="${line#*"$TAB"}"
  case "$commit" in ''|*[!0-9a-f]*) return 0 ;; esac
  [ "${#commit}" -ge 40 ] && [ "$rel" = "$BUNDLE_REL" ] || return 0
  git -C "$PRIVATE" cat-file -e "$commit^{commit}" 2>/dev/null || return 0
  printf '%s\n' "$commit"
}

record_applied() {
  local dir tmp
  dir="$(dirname "$APPLIED_STATE")"
  (umask 077 && mkdir -p "$dir") || return 1
  tmp="$(mktemp "$dir/.pi-config-applied.XXXXXX")" || return 1
  printf '%s\t%s\n' "$PRIVATE_COMMIT" "$BUNDLE_REL" > "$tmp" && mv -f "$tmp" "$APPLIED_STATE" \
    || { rm -f "$tmp"; return 1; }
}

previous_bundle_args() {
  local applied entries name sha
  PREVIOUS_ARGS=(--protect-local) PREVIOUS_NOTE=""
  applied="$(applied_commit)"
  if [ -z "$applied" ]; then
    PREVIOUS_NOTE="no record of a previously applied baseline; every differing live file counts as a local change"
    return 0
  fi
  if [ "$applied" = "$PRIVATE_COMMIT" ]; then PREVIOUS_ARGS+=(--previous-bundle "$BUNDLE"); return 0; fi
  entries="$(tree_entries "$applied" "$BUNDLE_REL")" || {
    case "$entries" in *"is not tracked"*) PREVIOUS_NOTE="the last applied commit has no baseline"; return 0 ;; esac
    return 1
  }
  PREVIOUS_DIR="$(mktemp -d "${TMPDIR:-/tmp}/dot-update-previous.XXXXXX")" || return 1
  while IFS="$TAB" read -r name sha; do
    mkdir -p "$PREVIOUS_DIR/$(dirname "$name")" \
      && git -C "$PRIVATE" cat-file blob "$sha" > "$PREVIOUS_DIR/$name" || return 1
  done <<EOF
$entries
EOF
  PREVIOUS_ARGS+=(--previous-bundle "$PREVIOUS_DIR/$BUNDLE_REL")
}

if ! has_baseline; then
  say_skip "no pi-config baseline (set DOTFILES_PI_SCAFFOLD_DIR in local.env)"
else
  pi_gate="$(gate_reason 1)"
  [ -n "$pi_gate" ] || pi_gate="$(tree_problem "$BUNDLE" baseline "$PRIVATE_COMMIT")"
  if [ "$DRY_RUN" = 1 ]; then
    [ -z "$pi_gate" ] || say_warn "apply + packages: a real update would skip them — $pi_gate"
    applied="$(applied_commit)" guard=()
    if [ "$YES" = 1 ]; then guard=()
    elif [ -z "$applied" ]; then guard=(--protect-local)
    elif [ "$applied" = "$PRIVATE_COMMIT" ]; then guard=(--protect-local --previous-bundle "$BUNDLE")
    else note "guard preview skipped: the last applied baseline (${applied:0:7}) is not the current commit; a real update compares against it"
    fi
    rc=0; capture pi_config apply ${guard[@]+"${guard[@]}"} || rc=$?
    would_skip=0
    if [ "$rc" = 3 ] && [ "${#guard[@]}" -gt 0 ]; then
      would_skip=1
      say_warn "apply (preview) — live files have local changes, so a real update would skip apply; $REVIEW_HINT"
      log_lines | grep -E -- '^local change ' | indent
    elif [ "$rc" = 0 ]; then
      say_ok "apply (preview) — $(summary 'managed files;')"
      log_lines | grep -E -- "$CHANGE_LINES" | indent
    else
      say_fail "apply (preview) failed (exit $rc)"; log_lines | indent
    fi
    run_step "packages (preview)" '' say_fail "" pi_config packages
    if [ "$would_skip" = 1 ]; then check_hint="a real update would not apply it (local changes above)"
    else check_hint="./dot update would apply it"; fi
    run_step "check" 'managed files;' say_warn "$check_hint" pi_config check
  elif [ -n "$pi_gate" ]; then
    say_warn "apply + packages skipped — $pi_gate"
    run_step "check" 'managed files;' say_warn "" pi_config check
  else
    PREVIOUS_ARGS=() PREVIOUS_NOTE=""
    if [ "$YES" = 0 ] && ! previous_bundle_args; then
      say_fail "apply skipped — could not read the last applied baseline"
      run_step "check" 'managed files;' say_warn "" pi_config check
    else
      [ -z "$PREVIOUS_NOTE" ] || note "$PREVIOUS_NOTE"
      rc=0; capture pi_config apply --apply ${PREVIOUS_ARGS[@]+"${PREVIOUS_ARGS[@]}"} || rc=$?
      cleanup_previous; PREVIOUS_DIR=""
      if [ "$rc" = 3 ]; then
        say_warn "apply + packages skipped — live files differ from the previous baseline and may hold uncaptured local changes (nothing written); $REVIEW_HINT"
        log_lines | grep -E -- '^local change ' | indent
        run_step "check" 'managed files;' say_warn "" pi_config check
      elif [ "$rc" = 0 ]; then
        say_ok "apply — $(summary 'managed files;')"
        log_lines | grep -E -- "$CHANGE_LINES" | indent
        if run_step "packages" '' say_fail "Pi config is applied but packages are not; fix and rerun" \
          pi_config packages --apply; then
          if log_lines | grep -Eq '^(install|npm install) '; then
            note "  restart Pi sessions to load package changes"
            note "  $STATUS_SMOKE_HINT"
          fi
          record_applied || say_warn "could not record the applied baseline in $APPLIED_STATE"
        fi
        run_step "check" 'managed files;' say_fail "" pi_config check
      else
        say_fail "apply failed (exit $rc)"; log_lines | indent
        say_skip "packages: skipped (apply failed)"
        say_skip "check: skipped (apply failed)"
      fi
    fi
  fi
fi

rex_present() {
  [ -n "${REX_BIN:-}" ] && [ -x "$REX_BIN" ] && return 0
  command -v rex >/dev/null 2>&1 && return 0
  [ -n "${REX_BIN_DIR:-}" ] && [ -x "$REX_BIN_DIR/rex" ] && return 0
  [ -x "$HOME/Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/Rex Server.app/Contents/MacOS/rex" ]
}

REPLACE_LINES='^would replace '
rex_preview() {
  local rc=0
  capture rex_config --dry-run || rc=$?
  REX_REPLACE="$(log_lines | grep -Ec -- "$REPLACE_LINES")"
  REX_INSTALL="$(log_lines | grep -Ec -- '^would install ')"
  return "$rc"
}
REVIEW_MSG="image paste config: needs manual review (./dot rex config, then --force)"

section "Rex"
if [ "$OS" != Darwin ]; then
  say_skip "image paste config: skipped (Mac only)"
elif ! rex_present; then
  say_skip "image paste config: Rex not installed"
else
  rex_gate=""
  if [ -n "$OVERLAY" ] && [ -e "$OVERLAY" ]; then
    rex_gate="$(gate_reason 1)"
    [ -n "$rex_gate" ] || rex_gate="$(tree_problem "$OVERLAY" overlay "$PRIVATE_COMMIT")"
  else
    rex_gate="$(gate_reason 0)"
  fi
  if [ "$DRY_RUN" = 1 ]; then
    [ -z "$rex_gate" ] || say_warn "image paste config: a real update would skip apply — $rex_gate"
    if ! rex_preview; then
      say_fail "image paste config (preview) failed"; log_lines | indent
    elif [ "$REX_REPLACE" -gt 0 ]; then
      say_warn "$REVIEW_MSG — update will not replace $(plural "$REX_REPLACE" "differing file")"
      log_lines | grep -E -- "$CHANGE_LINES" | indent
    else
      if [ "$REX_INSTALL" -gt 0 ]; then say_ok "image paste config (preview) — $(plural "$REX_INSTALL" "pending install")"
      else say_ok "image paste config (preview) — no changes"; fi
      log_lines | grep -E -- "$CHANGE_LINES" | indent
      run_step "image paste config check" '^Rex configuration matches' say_warn \
        "./dot update would install it" rex_config --check
    fi
  elif [ -n "$rex_gate" ]; then
    say_warn "image paste config apply skipped — $rex_gate"
    run_step "image paste config check" '^Rex configuration matches' say_warn "" rex_config --check
  elif ! rex_preview; then
    say_fail "image paste config preview failed"; log_lines | indent
  elif [ "$REX_REPLACE" -gt 0 ]; then
    say_warn "$REVIEW_MSG — not applied; $(plural "$REX_REPLACE" "file") would need --force"
    log_lines | grep -E -- "$REPLACE_LINES" | indent
  elif capture rex_config --apply; then
    say_ok "image paste config apply — $(summary '^Rex configuration matches')"
    log_lines | grep -E -- "$CHANGE_LINES" | indent
    run_step "image paste config check" '^Rex configuration matches' say_fail "" rex_config --check
  elif log_lines | grep -q '^Existing config differs'; then
    say_warn "$REVIEW_MSG — not applied"
    log_lines | grep '^Existing config differs' | indent
  else
    say_fail "image paste config apply failed — review the diff; update never uses --force"
    log_lines | indent
    say_skip "image paste config check: skipped (apply failed)"
  fi
fi
if [ -e "$HOME/.local/bin/rex-safe-upgrade" ]; then
  run_step "rex-safe-upgrade check" 'match source' say_warn "run ./dot rex install --apply" \
    in_home "$DOT" rex install --check
else
  say_skip "rex-safe-upgrade: not installed (./dot rex install --apply to opt in)"
fi
rexboard_rc=0
capture in_home "$DOT" rexboard --check || rexboard_rc=$?
case "$rexboard_rc" in
  0) say_ok "rexboard check — $(summary '^rexboard')" ;;
  3) say_skip "rexboard: not installed (./dot rexboard --apply to opt in)" ;;
  *) say_warn "rexboard check failed (exit $rexboard_rc) — see ./dot rexboard and docs/rexboard.md"
     log_lines | indent ;;
esac
leaf_rc=0
capture in_home "$DOT" leaf --check || leaf_rc=$?
case "$leaf_rc" in
  0) say_ok "leaf check — $(summary '^leaf')" ;;
  3) say_skip "leaf: not installed (./dot leaf --apply to opt in)" ;;
  *) say_warn "leaf check failed (exit $leaf_rc) — see ./dot leaf and docs/leaf.md"
     log_lines | indent ;;
esac
leaf_pi_rc=0
capture in_home "$DOT" leaf pi --check || leaf_pi_rc=$?
case "$leaf_pi_rc" in
  0) say_ok "leaf pi check — $(summary '^leaf pi')" ;;
  3) say_skip "leaf pi: not installed (./dot leaf pi --apply to opt in)" ;;
  *) say_warn "leaf pi check failed (exit $leaf_pi_rc) — see ./dot leaf pi and docs/leaf.md"
     log_lines | indent ;;
esac

if [ "$N_FAIL" -gt 0 ]; then color="$C_FAIL"; elif [ "$N_WARN" -gt 0 ]; then color="$C_WARN"; else color="$C_OK"; fi
printf '\n%sSummary: %d ok, %s, %d failed, %d skipped%s\n' "$color" "$N_OK" \
  "$(plural "$N_WARN" warning)" "$N_FAIL" "$N_SKIP" "$C_RESET"
[ "$N_FAIL" -eq 0 ]
