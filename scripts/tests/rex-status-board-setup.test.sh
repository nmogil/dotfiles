#!/usr/bin/env bash
# setup-rex-status-board.sh: temp HOME, stub systemctl. Never touches the real
# systemd user manager.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SETUP="$ROOT/scripts/setup-rex-status-board.sh"
T="$(cd "$(mktemp -d)" && pwd -P)"; trap 'rm -rf "$T"' EXIT   # real path: macOS /var is a symlink
fail() { echo "FAIL: $*" >&2; exit 1; }
if [ "$(uname -s)" != Linux ]; then
  out="$(HOME="$T" bash "$SETUP" --apply)"; case "$out" in *"Linux only"*) echo "ok (non-Linux skip)"; exit 0 ;; esac
  fail "non-Linux did not skip"
fi
mkdir -p "$T/bin"
cat > "$T/bin/systemctl" <<'STUB'
#!/usr/bin/env bash
echo "$*" >> "$STUB_LOG"
case "$*" in
  "--user is-enabled rex-status-board.timer") [ -f "$STUB_ENABLED" ] && echo enabled || { echo not-found; exit 1; } ;;
  "--user enable --now rex-status-board.timer") touch "$STUB_ENABLED" ;;
  "--user restart rex-status-board.service") [ -z "${STUB_FAIL_START:-}" ] || exit 1 ;;
esac
STUB
chmod +x "$T/bin/systemctl"
export HOME="$T/home" XDG_CONFIG_HOME="$T/home/.config" SYSTEMCTL="$T/bin/systemctl" STUB_LOG="$T/calls" STUB_ENABLED="$T/enabled"
mkdir -p "$HOME"; : > "$STUB_LOG"

set +e; bash "$SETUP" --check >/dev/null; rc=$?; set -e
[ "$rc" -eq 3 ] || fail "--check before install: want 3, got $rc"
bash "$SETUP" >/dev/null                                      # dry-run
[ ! -e "$HOME/.local/bin/rex-status-board" ] || fail "dry-run installed something"
set +e; out="$(bash "$SETUP" --apply 2>&1)"; rc=$?; set -e
[ "$rc" -eq 1 ] && [[ "$out" == *"no config"* ]] || fail "--apply without config: want refusal, got $rc: $out"
[ ! -e "$HOME/.local/bin/rex-status-board" ] || fail "refused --apply still installed"

mkdir -p "$XDG_CONFIG_HOME/rex-status-board"; echo '{}' > "$XDG_CONFIG_HOME/rex-status-board/config.json"
set +e; out="$(bash "$SETUP" --apply 2>&1)"; rc=$?; set -e
[ "$rc" -eq 1 ] && [[ "$out" == *"config check failed"* ]] || fail "--apply with an invalid config: want refusal, got $rc: $out"
[ ! -e "$HOME/.local/bin/rex-status-board" ] || fail "invalid config still installed"
cat > "$XDG_CONFIG_HOME/rex-status-board/config.json" <<JSON
{"boards": {"main": {"path": "$T/board.md"}}, "hosts": [{"name": "here", "board": "main"}]}
JSON
# A failed first run must leave the timer off.
STUB_FAIL_START=1 bash "$SETUP" --apply >/dev/null 2>&1 && fail "--apply passed with a failed first run"
grep -qx -- "--user enable --now rex-status-board.timer" "$STUB_LOG" && fail "timer enabled after a failed first run"
bash "$SETUP" --apply >/dev/null || fail "--apply failed"
cmp -s "$ROOT/scripts/rex-status-board.py" "$HOME/.local/bin/rex-status-board" || fail "script not installed"
[ -x "$HOME/.local/bin/rex-status-board" ] || fail "script not executable"
cmp -s "$ROOT/templates/rex-status-board/rex-status-board.timer" "$XDG_CONFIG_HOME/systemd/user/rex-status-board.timer" || fail "timer not installed"
grep -qx -- "--user enable --now rex-status-board.timer" "$STUB_LOG" || fail "timer not enabled"
grep -qx -- "--user restart rex-status-board.service" "$STUB_LOG" || fail "no first run"
if grep -E -- "(disable|stop|mask) " "$STUB_LOG" || grep -E -- "restart " "$STUB_LOG" | grep -v -x -- "--user restart rex-status-board.service"; then fail "touched other unit state"; fi
bash "$SETUP" --check >/dev/null || fail "--check after install"
echo "# local edit" >> "$HOME/.local/bin/rex-status-board"
set +e; bash "$SETUP" --check >/dev/null; rc=$?; set -e
[ "$rc" -eq 1 ] || fail "--check with a differing script: want 1, got $rc"
echo "ok rex-status-board-setup"
