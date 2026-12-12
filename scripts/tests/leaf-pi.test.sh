#!/usr/bin/env bash
# Tests for scripts/setup-leaf-pi.sh (./dot leaf pi). Hermetic: a temp HOME, a
# copy of the installer and template beside a fixture release.pins, a fixture
# leaf that prints skills and logs how it was run, and a stub uname.
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TMP="$(cd -P "$(mktemp -d)" && pwd -P)"
trap 'chmod -R u+w "$TMP" 2>/dev/null; rm -rf "$TMP"' EXIT
pass=0; failn=0
ok()  { printf 'ok   %s\n' "$1"; pass=$((pass+1)); }
bad() { printf 'FAIL %s\n' "$1"; failn=$((failn+1)); [ -f "$OUT" ] && sed 's/^/       /' "$OUT"; }
die() { echo "fixture error: $*" >&2; exit 1; }
sha() { if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1; }

OUT="$TMP/out"; REPO="$TMP/repo"; STUB="$TMP/stub"; CALLS="$TMP/leaf-calls"
mkdir -p "$REPO/scripts" "$REPO/config/leaf" "$REPO/templates/leaf" "$STUB" || die mkdir
cp "$ROOT/scripts/setup-leaf-pi.sh" "$REPO/scripts/" || die "copy installer"
cp "$ROOT/templates/leaf/leaf-review-tools.ts" "$REPO/templates/leaf/" || die "copy template"
TEMPLATE="$REPO/templates/leaf/leaf-review-tools.ts"
SKILLS="leaf leaf-plan leaf-review leaf-config leaf-sim leaf-design"

# Fixture leaf: `agent skill <name>` prints a skill; every run is logged with
# its HOME and the names of its environment variables.
cat > "$TMP/leaf" <<EOF
#!/bin/sh
echo "argv=\$* HOME=\$HOME env=\$(env | cut -d= -f1 | sort | tr '\n' ' ')" >> "$CALLS"
case "\$1 \$2" in
  "agent skill") printf -- '---\nname: %s\ndescription: fixture skill %s\n---\n\n# %s\n' "\$3" "\$3" "\$3" ;;
  *) exit 9 ;;
esac
EOF
chmod 755 "$TMP/leaf"
LEAF_SHA="$(sha "$TMP/leaf")"
cat > "$REPO/config/leaf/release.pins" <<EOF
LEAF_VERSION=9.9.9
LEAF_DARWIN_ARM64_BINARY_SHA256=$LEAF_SHA
LEAF_LINUX_X86_64_BINARY_SHA256=$LEAF_SHA
EOF
cat > "$STUB/uname" <<'EOF'
#!/bin/sh
case "${1:-}" in -m) echo "${STUB_ARCH:-arm64}" ;; *) echo "${STUB_OS:-Darwin}" ;; esac
EOF
chmod 755 "$STUB/uname"

H="$TMP/home"
EXT="$H/.pi/agent/extensions/leaf-review-tools.ts"
UP="$H/.pi/agent/extensions/leaf-margin.ts"
skill() { printf '%s/.agents/skills/%s/SKILL.md' "$H" "$1"; }
expected_skill() { printf -- '---\nname: %s\ndescription: fixture skill %s\n---\n\n# %s\n' "$1" "$1" "$1"; }
stamped_skill() { printf -- '---\nname: %s\ndescription: fixture skill %s\nmetadata:\n  leaf-skill: "0123456789abcdef"\n---\n\n# %s\n' "$1" "$1" "$1"; }
# The opening comment block Leaf v0.21.1 writes, then a stand-in body.
UPSTREAM_HEAD='/**
 * leaf-margin: hand plans and changes to the person for review in leaf.
 *
 * Installed by `leaf agent setup`. Delete this file to remove it.
 * Run `leaf agent setup` again to refresh it; edit a copy rather than this file.
 */'
UPSTREAM_TEXT="$UPSTREAM_HEAD
export default function (pi) {}
"

fresh() {  # fresh [with-leaf]
  chmod -R u+w "$H" 2>/dev/null; rm -rf "$H" "$CALLS" "$TMP/outside"*
  mkdir -p "$H/.pi/agent/extensions" "$H/.agents/skills" || die mkdir
  if [ "${1:-}" = with-leaf ]; then mkdir -p "$H/.local/bin" && cp "$TMP/leaf" "$H/.local/bin/leaf" || die leaf; fi
}
all_skills_installed() {  # every skill is exactly what the fixture leaf prints
  local name
  for name in $SKILLS; do [ "$(cat "$(skill "$name")")" = "$(expected_skill "$name")" ] || return 1; done
}
run() {
  (cd "$TMP" && perl -e 'alarm shift @ARGV; exec @ARGV or die "exec: $!\n"' 60 env -i HOME="$H" PATH="$STUB:/usr/bin:/bin" \
    STUB_OS="${STUB_OS:-Darwin}" STUB_ARCH="${STUB_ARCH:-arm64}" \
    REX_CONFIG="$TMP/must-not-be-read" XDG_CONFIG_HOME="$TMP/must-not-be-read" ${TEST_AGENT_DIR:+PI_CODING_AGENT_DIR="$TEST_AGENT_DIR"} \
    "$BASH" "$REPO/scripts/setup-leaf-pi.sh" "$@") > "$OUT" 2>&1
  RC=$?
}
has() { grep -Fq -- "$1" "$OUT"; }
tree() { (cd "$H" && find . -mindepth 1 | LC_ALL=C sort); }

# --- usage ---------------------------------------------------------------------
fresh; run --bogus
[ "$RC" = 2 ] && has usage && ok "unknown option exits 2" || bad "unknown option exits 2"
fresh; run --force
[ "$RC" = 2 ] && ok "--force needs --apply" || bad "--force needs --apply"
"$ROOT/dot" leaf pi --help > "$OUT" 2>&1; RC=$?
[ "$RC" = 0 ] && has "usage: ./dot leaf pi" && ok "./dot leaf pi reaches the Pi installer" || bad "./dot leaf pi reaches the Pi installer"
"$ROOT/dot" leaf --help > "$OUT" 2>&1; RC=$?
[ "$RC" = 0 ] && has "usage: ./dot leaf [" && ok "./dot leaf without pi still reaches the binary installer" \
  || bad "./dot leaf without pi still reaches the binary installer"

# --- fresh machine ---------------------------------------------------------------
fresh; run --check
[ "$RC" = 3 ] && has "not installed" && [ ! -e "$CALLS" ] && ok "--check exits 3 when nothing is installed (without running leaf)" \
  || bad "--check exits 3 when nothing is installed (without running leaf)"
before="$(tree)"; run --apply
[ "$RC" = 1 ] && has "./dot leaf --apply first" && [ "$(tree)" = "$before" ] \
  && ok "--apply needs the pinned leaf and writes nothing without it" || bad "--apply needs the pinned leaf and writes nothing without it"
fresh with-leaf; before="$(tree)"; run
[ "$RC" = 0 ] && has "Pi extension: not installed" && has "skill leaf-sim: not installed" && has "skill leaf-design: not installed" && [ "$(tree)" = "$before" ] \
  && ok "dry-run (default) reports every install and writes nothing" || bad "dry-run (default) reports every install and writes nothing"
run --apply
if [ "$RC" = 0 ] && cmp -s "$EXT" "$TEMPLATE" && all_skills_installed && has "installed $EXT" \
  && [ ! -e "$H/.local/state/dotfiles/leaf-backups" ]; then
  ok "--apply installs the extension and the six skills from leaf agent skill"
else bad "--apply installs the extension and the six skills from leaf agent skill"; fi
run --check
[ "$RC" = 0 ] && has "match leaf 9.9.9" && ok "--check passes after --apply" || bad "--check passes after --apply"
run --apply
[ "$RC" = 0 ] && ! has "installed /" && has "nothing to do" && [ ! -e "$H/.local/state/dotfiles/leaf-backups" ] && ok "--apply is idempotent" || bad "--apply is idempotent"

# --- how leaf runs -------------------------------------------------------------------
if [ -s "$CALLS" ] && ! grep -v '^argv=agent skill leaf\(-plan\|-review\|-config\|-sim\|-design\)\? ' "$CALLS" | grep -q . \
  && ! grep -q "HOME=$H " "$CALLS" && ! grep -Eq 'env=.*(REX_CONFIG|XDG_CONFIG_HOME|PI_CODING_AGENT_DIR)' "$CALLS"; then
  ok "leaf runs only as 'leaf agent skill <name>', with a temporary HOME and no Rex or XDG config"
else bad "leaf runs only as 'leaf agent skill <name>', with a temporary HOME and no Rex or XDG config"; cat "$CALLS"; fi
grep -q 'agent setup' "$CALLS" && bad "leaf agent setup is never run" || ok "leaf agent setup is never run"

# --- what leaf agent setup left on Noah's machines ------------------------------------
fresh with-leaf; printf '%s' "$UPSTREAM_TEXT" > "$UP"
for name in $SKILLS; do mkdir -p "$(dirname "$(skill "$name")")"; stamped_skill "$name" > "$(skill "$name")"; done
run --check
[ "$RC" = 1 ] && has "Leaf's leaf-margin.ts: installed" && has "skill leaf: Leaf's own stamped copy" && has "Pi extension: not installed" \
  && has "drift" && ok "--check reports Leaf's own leaf-margin.ts and stamped skills as drift" \
  || bad "--check reports Leaf's own leaf-margin.ts and stamped skills as drift"
run --apply
backup="$(find "$H/.local/state/dotfiles/leaf-backups" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | head -1)"
if [ "$RC" = 0 ] && [ ! -e "$UP" ] && cmp -s "$EXT" "$TEMPLATE" && all_skills_installed && [ -n "$backup" ] \
  && [ "$(cat "$backup/pi-extensions/leaf-margin.ts")" = "$(printf '%s' "$UPSTREAM_TEXT")" ] \
  && [ "$(cat "$backup/skills/leaf/SKILL.md")" = "$(stamped_skill leaf)" ]; then
  ok "--apply (no --force) removes Leaf's generated leaf-margin.ts and rewrites its stamped skills, with backups"
else bad "--apply (no --force) removes Leaf's generated leaf-margin.ts and rewrites its stamped skills, with backups"; fi
run --check
[ "$RC" = 0 ] && ok "--check passes after migrating from leaf agent setup's files" || bad "--check passes after migrating from leaf agent setup's files"

# --- files that aren't Leaf's or ours ------------------------------------------------
fresh with-leaf; printf '// my own leaf tools\n' > "$UP"; before="$(tree)"
run --apply
[ "$RC" = 1 ] && has "not the file leaf agent setup writes" && [ "$(tree)" = "$before" ] \
  && [ "$(cat "$UP")" = '// my own leaf tools' ] && ok "a leaf-margin.ts without Leaf's header is never removed (nothing written)" \
  || bad "a leaf-margin.ts without Leaf's header is never removed (nothing written)"
run --apply --force
[ "$RC" = 1 ] && [ "$(cat "$UP")" = '// my own leaf tools' ] && ok "... not even with --force" || bad "... not even with --force"
run --check
[ "$RC" = 1 ] && ok "--check fails on a foreign leaf-margin.ts" || bad "--check fails on a foreign leaf-margin.ts"
fresh with-leaf; run --apply; printf '// edited\n' >> "$EXT"; edited="$(cat "$EXT")"
run --apply
[ "$RC" = 1 ] && [ "$(cat "$EXT")" = "$edited" ] && has "--apply --force" && ok "a differing extension is left alone without --force" \
  || bad "a differing extension is left alone without --force"
run --check
[ "$RC" = 1 ] && has "Pi extension: differs" && ok "--check reports a differing extension" || bad "--check reports a differing extension"
ln "$EXT" "$TMP/outside-hardlink"
run --apply --force
backup="$(find "$H/.local/state/dotfiles/leaf-backups" -name leaf-review-tools.ts 2>/dev/null | head -1)"
[ "$RC" = 0 ] && cmp -s "$EXT" "$TEMPLATE" && [ "$(cat "$backup")" = "$edited" ] && [ "$(cat "$TMP/outside-hardlink")" = "$edited" ] \
  && ok "--apply --force backs up and replaces it, never writing through a hard link" \
  || bad "--apply --force backs up and replaces it, never writing through a hard link"
fresh with-leaf; run --apply; printf 'my notes\n' >> "$(skill leaf-plan)"
run --apply
[ "$RC" = 1 ] && grep -q 'my notes' "$(skill leaf-plan)" && ok "an edited skill is left alone without --force" \
  || bad "an edited skill is left alone without --force"
run --apply --force
[ "$RC" = 0 ] && all_skills_installed && ok "--apply --force replaces an edited skill" || bad "--apply --force replaces an edited skill"

# --- only Leaf's exact opening comment block marks its own leaf-margin.ts ---------------
not_leafs() {  # not_leafs <name> <content>: --apply --force refuses it and leaves it as it was
  fresh with-leaf; printf '%s' "$2" > "$UP"; before="$(tree)"
  run --apply --force
  [ "$RC" = 1 ] && [ "$(cat "$UP")" = "$(printf '%s' "$2")" ] && [ "$(tree)" = "$before" ] && has "not the file leaf agent setup writes" \
    && ok "refuses to remove a leaf-margin.ts with $1" || bad "refuses to remove a leaf-margin.ts with $1"
}
not_leafs "the phrase inside a string" 'const note = "Installed by `leaf agent setup`. Delete this file to remove it.";
export default function (pi) {}
'
not_leafs "the phrase in an unrelated comment" '// my tools
// Installed by `leaf agent setup`. Delete this file to remove it.
export default function (pi) {}
'
not_leafs "Leaf's block after a blank line" "
$UPSTREAM_TEXT"
not_leafs "Leaf's block missing its last line" '/**
 * leaf-margin: hand plans and changes to the person for review in leaf.
 *
 * Installed by `leaf agent setup`. Delete this file to remove it.
 */
'
not_leafs "Leaf's block truncated after its fifth line" "$(printf '%s\n' "$UPSTREAM_HEAD" | head -n 5)"
not_leafs "Leaf's block with a wrong sixth line" "$(printf '%s\n' "$UPSTREAM_HEAD" | head -n 5)
 **/
export default function (pi) {}
"
not_leafs "Leaf's block with CRLF line ends" "$(printf '%s' "$UPSTREAM_TEXT" | sed 's/$/\r/')"

# --- profile paths ------------------------------------------------------------------------
fresh with-leaf; mkdir -p "$H/rel/extensions"; before="$(tree)"
TEST_AGENT_DIR="rel" run --apply
[ "$RC" = 1 ] && has "PI_CODING_AGENT_DIR must be an absolute path" && [ "$(tree)" = "$before" ] && [ ! -e "$CALLS" ] \
  && ok "a relative PI_CODING_AGENT_DIR is refused before anything runs or is written" \
  || bad "a relative PI_CODING_AGENT_DIR is refused before anything runs or is written"
TEST_AGENT_DIR="rel" run --check
[ "$RC" = 1 ] && has "PI_CODING_AGENT_DIR must be an absolute path" && ok "... by --check too (update and doctor run it from HOME)" \
  || bad "... by --check too (update and doctor run it from HOME)"
fresh with-leaf; OTHER="$TMP/outside-agent"; mkdir -p "$OTHER/extensions"; printf '// mine\n' > "$OTHER/extensions/leaf-review-tools.ts"
printf '%s' "$UPSTREAM_TEXT" > "$OTHER/extensions/leaf-margin.ts"
TEST_AGENT_DIR="$OTHER" run --apply --force
backup="$(find "$H/.local/state/dotfiles/leaf-backups" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | head -1)"
if [ "$RC" = 0 ] && [ -n "$backup" ] && [ "$(cat "$backup/pi-extensions/leaf-review-tools.ts")" = '// mine' ] \
  && [ "$(cat "$backup/pi-extensions/leaf-margin.ts")" = "$(printf '%s' "$UPSTREAM_TEXT")" ] \
  && [ "$(cd "$backup" && find . -type f | LC_ALL=C sort)" = "./pi-extensions/leaf-margin.ts
./pi-extensions/leaf-review-tools.ts" ]; then
  ok "backups use fixed names inside the run's backup directory, even for an agent dir outside HOME"
else bad "backups use fixed names inside the run's backup directory, even for an agent dir outside HOME"; (cd "$backup" 2>/dev/null && find . -type f); fi
rm -rf "$OTHER"
fresh with-leaf; for name in $SKILLS; do mkdir -p "$(dirname "$(skill "$name")")"; stamped_skill "$name" > "$(skill "$name")"; done
run --apply
backup="$(find "$H/.local/state/dotfiles/leaf-backups" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | head -1)"
[ "$RC" = 0 ] && [ "$(cat "$backup/skills/leaf-sim/SKILL.md")" = "$(stamped_skill leaf-sim)" ] \
  && ok "skill backups go to skills/<name>/SKILL.md in the backup directory" \
  || bad "skill backups go to skills/<name>/SKILL.md in the backup directory"

# --- docs say what the tools do ------------------------------------------------------------
sed -n '/^## Updating the pin/,/^## /p' "$ROOT/docs/leaf.md" | grep -Fq './dot leaf pi --apply --force' \
  && ok "docs/leaf.md: after a pin bump, review the skill drift, then ./dot leaf pi --apply --force" \
  || bad "docs/leaf.md: after a pin bump, review the skill drift, then ./dot leaf pi --apply --force"
if grep -n 'not even temp files\|not even transient temp files' "$ROOT/README.md" "$ROOT/AGENTS.md" "$ROOT/scripts/update.sh"; then
  bad "README, AGENTS and update.sh no longer claim ./dot update --dry-run writes no temp files at all"
else ok "README, AGENTS and update.sh no longer claim ./dot update --dry-run writes no temp files at all"; fi
# update applies the Pi baseline into ~/.pi; only the Leaf checks promise not to write there.
if tr '\n' ' ' < "$ROOT/README.md" | tr -s ' ' | grep -Eq 'update never installs or replaces rexboard or Leaf, or writes into'; then
  bad "README limits the no-writes-into-~/.pi promise to the Leaf checks"
else ok "README limits the no-writes-into-~/.pi promise to the Leaf checks"; fi

# --- links and odd files are refused -----------------------------------------------------
refused() {  # refused <name> <setup-fn>: --apply --force fails and the outside file is untouched
  fresh with-leaf; printf 'outside\n' > "$TMP/outside"; mkdir -p "$TMP/outside-dir"
  "$2" || die "setup $1"
  run --apply --force
  [ "$RC" = 1 ] && [ "$(cat "$TMP/outside")" = outside ] && [ -z "$(ls -A "$TMP/outside-dir")" ] && ! has "installed /" \
    && ok "refuses $1" || bad "refuses $1"
}
l_ext() { ln -s "$TMP/outside" "$EXT"; }
l_upstream() { ln -s "$TMP/outside" "$UP"; }
l_skill() { mkdir -p "$H/.agents/skills/leaf" && ln -s "$TMP/outside" "$(skill leaf)"; }
l_skill_dir() { ln -s "$TMP/outside-dir" "$H/.agents/skills/leaf-sim"; }
l_skills() { rmdir "$H/.agents/skills" && ln -s "$TMP/outside-dir" "$H/.agents/skills"; }
l_agents() { rm -rf "$H/.agents" && ln -s "$TMP/outside-dir" "$H/.agents"; }
l_ext_dir() { rmdir "$H/.pi/agent/extensions" && ln -s "$TMP/outside-dir" "$H/.pi/agent/extensions"; }
d_ext() { mkdir "$EXT"; }
refused "a symlinked extension file" l_ext
refused "a symlinked leaf-margin.ts" l_upstream
refused "a symlinked SKILL.md" l_skill
refused "a symlinked skill directory" l_skill_dir
refused "a symlinked ~/.agents/skills" l_skills
refused "a symlinked ~/.agents" l_agents
refused "a symlinked extensions directory" l_ext_dir
refused "a directory where the extension goes" d_ext

# --- the pinned binary ---------------------------------------------------------------------
fresh with-leaf; printf '\n# tampered\n' >> "$H/.local/bin/leaf"; before="$(tree)"
run --apply
[ "$RC" = 1 ] && has "not the pinned leaf" && [ "$(tree)" = "$before" ] && [ ! -e "$CALLS" ] \
  && ok "a leaf that doesn't match the pin is never run, and nothing is written" \
  || bad "a leaf that doesn't match the pin is never run, and nothing is written"
fresh with-leaf; STUB_OS=Linux STUB_ARCH=x86_64 run --apply
[ "$RC" = 0 ] && all_skills_installed && ok "Linux x86_64 uses its own pin" || bad "Linux x86_64 uses its own pin"
fresh with-leaf; STUB_OS=Linux STUB_ARCH=aarch64 run --apply
[ "$RC" = 1 ] && has "no pinned leaf build" && ok "an unpinned platform is refused" || bad "an unpinned platform is refused"

# --- PI_CODING_AGENT_DIR -----------------------------------------------------------------------
fresh with-leaf; mkdir -p "$H/pi-other"
TEST_AGENT_DIR="$H/pi-other" run --apply
[ "$RC" = 0 ] && cmp -s "$H/pi-other/extensions/leaf-review-tools.ts" "$TEMPLATE" && [ ! -e "$EXT" ] \
  && ok "PI_CODING_AGENT_DIR picks the Pi agent directory" || bad "PI_CODING_AGENT_DIR picks the Pi agent directory"

echo
echo "leaf pi tests: $pass passed, $failn failed"
[ "$failn" -eq 0 ]
