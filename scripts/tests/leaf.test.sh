#!/usr/bin/env bash
# Tests for scripts/setup-leaf.sh (./dot leaf). Hermetic: a temp HOME, a copy
# of the installer beside a fixture release.pins, fixture releases served over
# file://, stub uname/id/rex, and temp directories standing in for
# /usr/local/bin and the rest of the default PATH. The test user stands in for
# root as a trusted owner (DOTFILES_LEAF_TRUSTED_UID).
set -uo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
# A physical path with no group/world-writable directory above it: the installer
# refuses links and shared directories above a binary it puts on root's PATH. A
# shared /tmp (as on CI runners) is, so use HOME there.
TMP="$(cd -P "$(mktemp -d)" && pwd -P)"
if perl -MFile::Basename -e 'my $d = dirname(shift); while (1) { my @s = lstat($d) or exit 0;
    exit 0 if $s[2] & 022; last if $d eq "/"; $d = dirname($d) } exit 1' "$TMP"; then
  rmdir "$TMP" && TMP="$(cd -P "$(mktemp -d "$HOME/.leaf-test.XXXXXX")" && pwd -P)"
fi
REAL_UID="$(id -u)"
trap 'chmod -R u+w "$TMP" 2>/dev/null; rm -rf "$TMP"' EXIT
pass=0; failn=0
ok()  { printf 'ok   %s\n' "$1"; pass=$((pass+1)); }
bad() { printf 'FAIL %s\n' "$1"; failn=$((failn+1)); [ -f "$OUT" ] && sed 's/^/       /' "$OUT"; }
die() { echo "fixture error: $*" >&2; exit 1; }
sha() { if command -v sha256sum >/dev/null 2>&1; then sha256sum "$1"; else shasum -a 256 "$1"; fi | cut -d' ' -f1; }

OUT="$TMP/out"
REPO="$TMP/repo"; STUB="$TMP/stub"; REL="$TMP/release"; LINKDIR="$TMP/usr-local-bin"; SYSBIN="$TMP/sysbin"
REXSTUB="$TMP/rex-app/rex"; LEAF_CALLS="$TMP/leaf-calls"
mkdir -p "$REPO/scripts" "$REPO/config/leaf" "$STUB" "$REL" "$TMP/rex-app" || die mkdir
mkdir -p "$REPO/scripts/lib" || die mkdir
cp "$ROOT/scripts/setup-leaf.sh" "$REPO/scripts/" || die "copy installer"
cp "$ROOT/scripts/lib/leaf-rex-block.pl" "$REPO/scripts/lib/" || die "copy classifier"

# Fixture releases: a top-level leaf (as upstream packages it) that logs its
# argv and environment, and on `rex install` writes its plugin and appends the
# block exactly as `leaf rex install` does.
build() {  # build <triple>
  local dir="$TMP/build-$1"
  mkdir -p "$dir" || die build
  cat > "$dir/leaf" <<EOF
#!/bin/sh
# fixture leaf for $1
echo "leaf \$* LEAF_REX=\${LEAF_REX:-}" >> "$LEAF_CALLS"
case "\$*" in
  "rex install")
    [ -z "\${STUB_LEAF_REX_FAIL:-}" ] || { echo "leaf: rex config check failed" >&2; exit 1; }
    cfg="\${REX_CONFIG:-\${XDG_CONFIG_HOME:-\$HOME/.config}/rex/init.lua}"
    plugin="\$(dirname "\$cfg")/plugins/leaf/init.lua"
    mkdir -p "\$(dirname "\$plugin")" && echo 'return {}' > "\$plugin"
    printf '\n-- >>> leaf >>>\n-- Managed by \`leaf rex install\`; \`leaf rex uninstall\` removes it.\n-- plugin: 0123456789abcdef\ndofile("%s").setup({ bin = { "%s" } })\n-- open: idle\n-- <<< leaf <<<\n' "\$plugin" "\$0" >> "\$cfg"
    echo "Leaf is in Rex's command palette." ;;
esac
EOF
  chmod 755 "$dir/leaf"
  echo MIT > "$dir/LICENSE"
  (cd "$dir" && tar -czf "$REL/leaf-$1.tar.gz" leaf LICENSE) || die tar
}
build aarch64-apple-darwin
build x86_64-unknown-linux-gnu
MAC_ARCHIVE_SHA="$(sha "$REL/leaf-aarch64-apple-darwin.tar.gz")"
MAC_BINARY_SHA="$(sha "$TMP/build-aarch64-apple-darwin/leaf")"
LINUX_ARCHIVE_SHA="$(sha "$REL/leaf-x86_64-unknown-linux-gnu.tar.gz")"
LINUX_BINARY_SHA="$(sha "$TMP/build-x86_64-unknown-linux-gnu/leaf")"

write_pins() {  # write_pins [linux-archive-sha] [linux-binary-sha]
  cat > "$REPO/config/leaf/release.pins" <<EOF
# fixture
LEAF_VERSION=9.9.9
LEAF_RELEASE_URL=file://$REL
LEAF_DARWIN_ARM64_ARCHIVE=leaf-aarch64-apple-darwin.tar.gz
LEAF_DARWIN_ARM64_ARCHIVE_SHA256=$MAC_ARCHIVE_SHA
LEAF_DARWIN_ARM64_BINARY_SHA256=$MAC_BINARY_SHA
LEAF_LINUX_X86_64_ARCHIVE=leaf-x86_64-unknown-linux-gnu.tar.gz
LEAF_LINUX_X86_64_ARCHIVE_SHA256=${1:-$LINUX_ARCHIVE_SHA}
LEAF_LINUX_X86_64_BINARY_SHA256=${2:-$LINUX_BINARY_SHA}
EOF
}

cat > "$STUB/uname" <<'EOF'
#!/bin/sh
case "${1:-}" in -m) echo "${STUB_ARCH:-x86_64}" ;; *) echo "${STUB_OS:-Linux}" ;; esac
EOF
cat > "$STUB/id" <<'EOF'
#!/bin/sh
case "${1:-}" in -u) echo "${STUB_UID:-1000}" ;; *) exit 1 ;; esac
EOF
printf '#!/bin/sh\necho "rex $*" >> "%s/rex-calls"\n' "$TMP" > "$REXSTUB"
chmod 755 "$STUB/uname" "$STUB/id" "$REXSTUB"

HOMEDIR="$TMP/home"
DST="$HOMEDIR/.local/bin/leaf"
CONFIG="$HOMEDIR/.config/rex/init.lua"
fresh() {
  chmod -R u+w "$HOMEDIR" "$LINKDIR" 2>/dev/null
  [ ! -f "$LEAF_CALLS" ] || cat "$LEAF_CALLS" >> "$TMP/leaf-calls-all"
  rm -rf "$HOMEDIR" "$LINKDIR" "$SYSBIN" "$LEAF_CALLS" "$TMP/rex-calls"
  mkdir -p "$HOMEDIR" "$LINKDIR" "$SYSBIN"; write_pins
}
# run <args...>: the installer under a PATH with only the stubs and /usr/bin:/bin,
# killed after 60 seconds so a hang fails the test instead of the suite.
run() {
  (cd "$TMP" && perl -e 'alarm shift @ARGV; exec @ARGV or die "exec: $!\n"' 60 env -i HOME="$HOMEDIR" PATH="${STUB_PATH:-$STUB}:/usr/bin:/bin" \
    STUB_OS="${STUB_OS:-Linux}" STUB_ARCH="${STUB_ARCH:-x86_64}" STUB_UID="${STUB_UID:-1000}" \
    STUB_LEAF_REX_FAIL="${STUB_LEAF_REX_FAIL:-}" REX_BIN="${TEST_REX_BIN-$REXSTUB}" \
    DOTFILES_LEAF_LINK_DIR="$LINKDIR" DOTFILES_LEAF_DEFAULT_PATH="${TEST_DEFAULT_PATH:-$LINKDIR:$SYSBIN}" \
    DOTFILES_LEAF_TRUSTED_UID="${TEST_TRUSTED_UID-$REAL_UID}" \
    "$BASH" "$REPO/scripts/setup-leaf.sh" "$@") > "$OUT" 2>&1
  RC=$?
}
mac() { STUB_OS=Darwin STUB_ARCH=arm64 run "$@"; }
has() { grep -Fq -- "$1" "$OUT"; }
home_files() { (cd "$HOMEDIR" && find . -mindepth 1 | LC_ALL=C sort); }
no_stage() {
  local f
  for f in "$HOMEDIR"/.local/bin/.leaf.*; do [ -e "$f" ] && return 1; done
  return 0
}
leaf_ran() { [ -s "$LEAF_CALLS" ]; }
rex_config_with() {  # rex_config_with <content>: a live Rex config
  mkdir -p "$(dirname "$CONFIG")" && printf '%s' "$1" > "$CONFIG" || die "rex config"
}

# --- usage -------------------------------------------------------------------
fresh; run --bogus
[ "$RC" = 2 ] && has "usage" && ok "unknown option exits 2" || bad "unknown option exits 2"
fresh; run --help
[ "$RC" = 0 ] && has "usage" && ok "--help prints usage" || bad "--help prints usage"
fresh; run --force
[ "$RC" = 2 ] && ok "--force needs --apply" || bad "--force needs --apply"

# --- ./dot passes every flag through ----------------------------------------
"$ROOT/dot" leaf --help > "$OUT" 2>&1; RC=$?
[ "$RC" = 0 ] && has "usage: ./dot leaf" && ok "./dot leaf --help reaches the installer with its flag" \
  || bad "./dot leaf --help reaches the installer with its flag"
"$ROOT/dot" leaf --bogus > "$OUT" 2>&1; RC=$?
[ "$RC" = 2 ] && ok "./dot leaf passes unknown flags through (exit 2)" || bad "./dot leaf passes unknown flags through (exit 2)"

# --- Linux: fresh machine ----------------------------------------------------
fresh; run
[ "$RC" = 0 ] && has "would install leaf 9.9.9" && has "Rex remote panes" && ! has "sudo" && ! has "ln -s" \
  && [ -z "$(home_files)" ] && [ -z "$(ls -A "$LINKDIR")" ] \
  && ok "Linux dry-run (default) as a non-root user reports the install and the PATH caveat, writes nothing" \
  || bad "Linux dry-run (default) as a non-root user reports the install and the PATH caveat, writes nothing"
fresh; STUB_UID=0 run
[ "$RC" = 0 ] && has "would link $LINKDIR/leaf -> $DST" && [ -z "$(ls -A "$LINKDIR")" ] \
  && ok "Linux dry-run as root reports the link it would make" || bad "Linux dry-run as root reports the link it would make"
fresh; run --check
[ "$RC" = 3 ] && has "not installed" && [ -z "$(home_files)" ] \
  && ok "Linux --check exits 3 when leaf is not installed" || bad "Linux --check exits 3 when leaf is not installed"
fresh; STUB_UID=0 run --apply
if [ "$RC" = 0 ] && has "installed leaf 9.9.9" && [ -f "$DST" ] && [ ! -L "$DST" ] && [ -x "$DST" ] \
  && [ "$(sha "$DST")" = "$LINUX_BINARY_SHA" ] && [ "$(home_files)" = "./.local
./.local/bin
./.local/bin/leaf" ] && [ -L "$LINKDIR/leaf" ] && [ "$(readlink "$LINKDIR/leaf")" = "$DST" ] && has "linked $LINKDIR/leaf"; then
  ok "Linux --apply as root installs the pinned binary and links it onto the default PATH"
else bad "Linux --apply as root installs the pinned binary and links it onto the default PATH"; fi
STUB_UID=0 run --check
[ "$RC" = 0 ] && has "matches the pinned 9.9.9 build" && has "default PATH" \
  && ok "Linux --check passes after install (binary + default PATH)" || bad "Linux --check passes after install (binary + default PATH)"
mv "$REL/leaf-x86_64-unknown-linux-gnu.tar.gz" "$REL/away" || die mv
STUB_UID=0 run --apply
[ "$RC" = 0 ] && has "already installed" && [ "$(readlink "$LINKDIR/leaf")" = "$DST" ] \
  && ok "Linux --apply is a no-op (no download) when everything matches" \
  || bad "Linux --apply is a no-op (no download) when everything matches"
mv "$REL/away" "$REL/leaf-x86_64-unknown-linux-gnu.tar.gz" || die mv
leaf_ran && bad "Linux never runs leaf" || ok "Linux never runs leaf"

# --- Linux: the default PATH -----------------------------------------------------
fresh; run --apply
[ "$RC" = 0 ] && [ "$(sha "$DST")" = "$LINUX_BINARY_SHA" ] && [ -z "$(ls -A "$LINKDIR")" ] \
  && has "not root" && has "Rex remote panes" && ! has "sudo" && ! has "ln -s" \
  && ok "Linux --apply as a non-root user installs to ~/.local/bin, says remote panes need the default PATH, no sudo recipe" \
  || bad "Linux --apply as a non-root user installs to ~/.local/bin, says remote panes need the default PATH, no sudo recipe"
run --check
[ "$RC" = 0 ] && has "Rex remote panes" && ! has "sudo" \
  && ok "Linux --check as a non-root user reports the PATH caveat without failing" \
  || bad "Linux --check as a non-root user reports the PATH caveat without failing"
cp -p "$DST" "$LINKDIR/leaf"
STUB_UID=0 run --check
[ "$RC" = 1 ] && has "not a direct link to $DST" && ok "Linux --check refuses a copy on the default PATH, even of the pinned build" \
  || bad "Linux --check refuses a copy on the default PATH, even of the pinned build"
rm -f "$LINKDIR/leaf"; (cd "$LINKDIR" && ln -s "../home/.local/bin/leaf" leaf)
STUB_UID=0 run --check
[ "$RC" = 1 ] && has "not a direct link to $DST" && ok "Linux --check refuses a relative link to ~/.local/bin/leaf" \
  || bad "Linux --check refuses a relative link to ~/.local/bin/leaf"
rm -f "$LINKDIR/leaf"; ln -s "$DST" "$TMP/mid"; ln -s "$TMP/mid" "$LINKDIR/leaf"
STUB_UID=0 run --check
[ "$RC" = 1 ] && has "not a direct link to $DST" && ok "Linux --check refuses a link through an intermediate link" \
  || bad "Linux --check refuses a link through an intermediate link"
rm -f "$LINKDIR/leaf" "$TMP/mid"
fresh; TEST_TRUSTED_UID="" STUB_UID=0 run --apply
[ "$RC" = 1 ] && [ -f "$DST" ] && [ -z "$(ls -A "$LINKDIR")" ] && has "not root-owned" \
  && ok "Linux --apply as root won't link a binary that root doesn't own onto the default PATH" \
  || bad "Linux --apply as root won't link a binary that root doesn't own onto the default PATH"
fresh; mkdir -p "$HOMEDIR/.local/bin"; chmod 775 "$HOMEDIR/.local/bin"
STUB_UID=0 run --apply
[ "$RC" = 1 ] && [ -f "$DST" ] && [ -z "$(ls -A "$LINKDIR")" ] && has "not root-owned" \
  && ok "Linux --apply as root won't link a binary in a group-writable directory onto the default PATH" \
  || bad "Linux --apply as root won't link a binary in a group-writable directory onto the default PATH"
fresh; chmod 777 "$LINKDIR"; STUB_UID=0 run --apply
[ "$RC" = 1 ] && [ -z "$(ls -A "$LINKDIR")" ] && has "not root-owned" \
  && ok "Linux --apply as root won't link into a world-writable /usr/local/bin" \
  || bad "Linux --apply as root won't link into a world-writable /usr/local/bin"
chmod 755 "$LINKDIR"
fresh; STUB_UID=0 run --apply; chmod 777 "$HOMEDIR/.local"
STUB_UID=0 run --check
[ "$RC" = 1 ] && has "not a direct link to $DST" && ok "Linux --check flags the link once a directory above its target is writable by others" \
  || bad "Linux --check flags the link once a directory above its target is writable by others"
chmod 755 "$HOMEDIR/.local"
fresh; STUB_UID=0 run --apply; rm -f "$LINKDIR/leaf"; ln -s "$DST" "$SYSBIN/leaf"
STUB_UID=0 run --check
[ "$RC" = 1 ] && has "$SYSBIN/leaf" && ok "Linux --check accepts only /usr/local/bin/leaf, not a link elsewhere on the default PATH" \
  || bad "Linux --check accepts only /usr/local/bin/leaf, not a link elsewhere on the default PATH"
rm -f "$SYSBIN/leaf"; ln -s "$TMP/nowhere" "$LINKDIR/leaf"
STUB_UID=0 run --check
[ "$RC" = 1 ] && has "not on the default PATH" && ok "Linux --check skips a dangling link the way sh's command -v does" \
  || bad "Linux --check skips a dangling link the way sh's command -v does"
rm -f "$LINKDIR/leaf"; ln -s "$LINKDIR/leaf2" "$LINKDIR/leaf"; ln -s "$LINKDIR/leaf" "$LINKDIR/leaf2"
STUB_UID=0 run --check
[ "$RC" = 1 ] && has "not on the default PATH" && ok "Linux --check gets past a symlink cycle on the default PATH (no hang)" \
  || bad "Linux --check gets past a symlink cycle on the default PATH (no hang)"
STUB_UID=0 run --apply
[ "$RC" = 1 ] && [ "$(readlink "$LINKDIR/leaf")" = "$LINKDIR/leaf2" ] && ! has "linked" \
  && ok "Linux --apply never replaces a broken link at /usr/local/bin/leaf" \
  || bad "Linux --apply never replaces a broken link at /usr/local/bin/leaf"
fresh; STUB_UID=0 run --apply; rm -f "$LINKDIR/leaf"; mkdir "$LINKDIR/leaf"
STUB_UID=0 run --check
[ "$RC" = 1 ] && has "not on the default PATH" && ok "Linux --check does not count a directory named leaf" \
  || bad "Linux --check does not count a directory named leaf"
STUB_UID=0 run --apply
[ "$RC" = 1 ] && [ -d "$LINKDIR/leaf" ] && [ -z "$(ls -A "$LINKDIR/leaf")" ] && ! has "linked" \
  && ok "Linux --apply never creates a link inside a directory named leaf" \
  || bad "Linux --apply never creates a link inside a directory named leaf"
fresh; TEST_DEFAULT_PATH="$SYSBIN" STUB_UID=0 run --apply
[ "$RC" = 1 ] && [ -L "$LINKDIR/leaf" ] && has "still doesn't resolve" \
  && ok "Linux --apply re-checks the default PATH after linking" \
  || bad "Linux --apply re-checks the default PATH after linking"
fresh; mkdir -p "$TMP/elsewhere"; printf '#!/bin/sh\n' > "$TMP/elsewhere/leaf"; chmod 755 "$TMP/elsewhere/leaf"
ln -s "$TMP/elsewhere/leaf" "$LINKDIR/leaf"
STUB_UID=0 run --apply
[ "$RC" = 1 ] && has "not a direct link to $DST" && [ "$(readlink "$LINKDIR/leaf")" = "$TMP/elsewhere/leaf" ] \
  && ok "Linux --apply leaves a default-PATH leaf that is not ours alone and fails" \
  || bad "Linux --apply leaves a default-PATH leaf that is not ours alone and fails"
fresh; printf 'copy\n' > "$LINKDIR/leaf"; chmod 755 "$LINKDIR/leaf"
STUB_UID=0 run --apply --force
[ "$RC" = 1 ] && [ "$(cat "$LINKDIR/leaf")" = copy ] && ok "Linux --apply --force never overwrites a file on the default PATH" \
  || bad "Linux --apply --force never overwrites a file on the default PATH"

# --- PATH order: one lookup, one rule, for the shadow check and the Linux check ----
fresh; STUB_UID=0 run --apply
STUB_PATH="$STUB:$LINKDIR:$HOMEDIR/.local/bin" STUB_UID=0 run --check
[ "$RC" = 0 ] && ! has "shadows" && ok "Linux --check accepts root's link when /usr/local/bin precedes ~/.local/bin on PATH" \
  || bad "Linux --check accepts root's link when /usr/local/bin precedes ~/.local/bin on PATH"
STUB_PATH="$STUB:$LINKDIR" STUB_UID=0 run --check
[ "$RC" = 0 ] && ! has "shadows" && ok "Linux --check accepts root's link when ~/.local/bin is absent from PATH" \
  || bad "Linux --check accepts root's link when ~/.local/bin is absent from PATH"
rm -f "$LINKDIR/leaf"; (cd "$LINKDIR" && ln -s "../home/.local/bin/leaf" leaf)
STUB_PATH="$STUB:$LINKDIR:$HOMEDIR/.local/bin" STUB_UID=0 run --check
[ "$RC" = 1 ] && has "shadows" && ok "Linux --check: a link of another shape ahead of ~/.local/bin on PATH shadows it" \
  || bad "Linux --check: a link of another shape ahead of ~/.local/bin on PATH shadows it"
fresh; STUB_OS=Darwin STUB_ARCH=arm64 run --apply; ln -s "$DST" "$LINKDIR/leaf"
STUB_PATH="$STUB:$LINKDIR:$HOMEDIR/.local/bin" mac --check
[ "$RC" = 1 ] && has "shadows" && ok "macOS --check: a /usr/local/bin link ahead of ~/.local/bin on PATH shadows it (Linux-root shape only)" \
  || bad "macOS --check: a /usr/local/bin link ahead of ~/.local/bin on PATH shadows it (Linux-root shape only)"
STUB_PATH="$STUB" mac --check
[ "$RC" = 0 ] && ! has "shadows" && ok "macOS --check passes when ~/.local/bin is absent from PATH and nothing shadows it" \
  || bad "macOS --check passes when ~/.local/bin is absent from PATH and nothing shadows it"

# --- Linux: verification failures install nothing ----------------------------
fresh; write_pins "$(printf '0%.0s' $(seq 1 64))"
STUB_UID=0 run --apply
[ "$RC" = 1 ] && has "checksum mismatch" && [ ! -e "$DST" ] && [ -z "$(ls -A "$HOMEDIR/.local/bin" 2>/dev/null)" ] \
  && [ -z "$(ls -A "$LINKDIR")" ] && ok "an archive checksum mismatch installs and links nothing" \
  || bad "an archive checksum mismatch installs and links nothing"
fresh; write_pins "" "$(printf 'a%.0s' $(seq 1 64))"
run --apply
[ "$RC" = 1 ] && has "binary checksum mismatch" && [ ! -e "$DST" ] && [ -z "$(ls -A "$HOMEDIR/.local/bin" 2>/dev/null)" ] \
  && ok "a binary checksum mismatch installs nothing" || bad "a binary checksum mismatch installs nothing"
fresh; write_pins "not-a-hash"
run --apply
[ "$RC" = 1 ] && has "release.pins" && [ ! -e "$DST" ] && ok "a malformed pin is refused before downloading" \
  || bad "a malformed pin is refused before downloading"
fresh; sed -i.bak '/^LEAF_LINUX_X86_64_BINARY_SHA256=/d' "$REPO/config/leaf/release.pins"; rm -f "$REPO/config/leaf/release.pins.bak"
run --check
[ "$RC" = 1 ] && has "LEAF_LINUX_X86_64_BINARY_SHA256" && ok "a missing pin fails --check" || bad "a missing pin fails --check"
fresh; printf 'LEAF_VERSION=$(touch %s/pwned)\n' "$TMP" > "$REPO/config/leaf/release.pins"
run --check
[ "$RC" = 1 ] && [ ! -e "$TMP/pwned" ] && ok "release.pins is parsed as data, never executed" \
  || bad "release.pins is parsed as data, never executed"

# --- Linux: an existing binary that is not the pinned build ----------------------
fresh; mkdir -p "$HOMEDIR/.local/bin"; printf '#!/bin/sh\ntouch "%s/ran-differing"\n' "$TMP" > "$DST"; chmod 755 "$DST"
before="$(sha "$DST")"
run --check
[ "$RC" = 1 ] && has "differs from the pinned 9.9.9 build" && ok "Linux --check reports a differing binary" \
  || bad "Linux --check reports a differing binary"
STUB_UID=0 run --apply
[ "$RC" = 1 ] && has "--force" && [ "$(sha "$DST")" = "$before" ] && [ -z "$(ls -A "$LINKDIR")" ] \
  && ok "Linux --apply leaves a differing binary alone without --force (and links nothing)" \
  || bad "Linux --apply leaves a differing binary alone without --force (and links nothing)"
run --dry-run
[ "$RC" = 0 ] && has "differs" && [ "$(sha "$DST")" = "$before" ] && ok "Linux dry-run reports the difference" \
  || bad "Linux dry-run reports the difference"
[ ! -e "$TMP/ran-differing" ] && ok "check, dry-run and apply never execute an unverified binary" \
  || bad "check, dry-run and apply never execute an unverified binary"
STUB_UID=0 run --apply --force
backup="$(find "$HOMEDIR/.local/state/dotfiles/leaf-backups" -type f -name leaf 2>/dev/null | head -1)"
if [ "$RC" = 0 ] && [ "$(sha "$DST")" = "$LINUX_BINARY_SHA" ] && [ -n "$backup" ] && [ "$(sha "$backup")" = "$before" ] \
  && has "backed up" && no_stage; then
  ok "Linux --apply --force backs up the differing binary, then installs the pin"
else bad "Linux --apply --force backs up the differing binary, then installs the pin"; fi
fresh; mkdir -p "$HOMEDIR/.local/bin" "$TMP/elsewhere"; printf 'x\n' > "$TMP/elsewhere/target"
ln -sf "$TMP/elsewhere/target" "$DST"
run --apply --force
[ "$RC" = 1 ] && has "symlink" && [ -L "$DST" ] && [ "$(cat "$TMP/elsewhere/target")" = x ] \
  && ok "a symlink at ~/.local/bin/leaf is refused, even with --force" \
  || bad "a symlink at ~/.local/bin/leaf is refused, even with --force"
fresh; mkdir -p "$HOMEDIR/.local/bin/leaf"
run --apply --force
[ "$RC" = 1 ] && [ -d "$DST" ] && [ -z "$(ls -A "$DST")" ] && ok "a directory at ~/.local/bin/leaf is refused and left empty" \
  || bad "a directory at ~/.local/bin/leaf is refused and left empty"
fresh; mkdir -p "$HOMEDIR/.local/bin"; chmod 555 "$HOMEDIR/.local/bin"
run --apply
[ "$RC" = 1 ] && [ ! -e "$DST" ] && ! has "installed leaf" && ok "an unwritable ~/.local/bin is a failure, not a success" \
  || bad "an unwritable ~/.local/bin is a failure, not a success"
chmod 755 "$HOMEDIR/.local/bin"
fresh; STUB_UID=0 run --apply; chmod 644 "$DST"
run --check
[ "$RC" = 1 ] && has "not executable" && ok "Linux --check flags a matching but non-executable binary" \
  || bad "Linux --check flags a matching but non-executable binary"
fresh; STUB_UID=0 run --apply; mkdir -p "$TMP/otherbin"; printf '#!/bin/sh\n' > "$TMP/otherbin/leaf"; chmod 755 "$TMP/otherbin/leaf"
STUB_PATH="$STUB:$TMP/otherbin:$HOMEDIR/.local/bin" run --check
[ "$RC" = 1 ] && has "shadows" && ok "Linux --check flags another leaf ahead of ~/.local/bin on PATH" \
  || bad "Linux --check flags another leaf ahead of ~/.local/bin on PATH"
# A hand install that appears while the release downloads is not overwritten.
fresh; cat > "$STUB/curl" <<'EOF'
#!/bin/sh
mkdir -p "$HOME/.local/bin" && printf 'raced\n' > "$HOME/.local/bin/leaf"
exec /usr/bin/curl "$@"
EOF
chmod 755 "$STUB/curl"
run --apply
[ "$RC" = 1 ] && [ "$(cat "$DST")" = raced ] && no_stage \
  && ok "a binary that appears during the download is never overwritten" \
  || bad "a binary that appears during the download is never overwritten"
rm -f "$STUB/curl"
fresh; STUB_ARCH=aarch64 run --apply
[ "$RC" = 1 ] && has "no pinned leaf build for Linux aarch64" && [ -z "$(home_files)" ] \
  && ok "Linux on another architecture is refused" || bad "Linux on another architecture is refused"

# --- macOS: pinned binary + Rex palette block -----------------------------------
fresh; rex_config_with '-- dotfiles init.lua
'
mac
[ "$RC" = 0 ] && has "would install leaf 9.9.9" && has "would run $DST rex install" && [ "$(home_files)" = "./.config
./.config/rex
./.config/rex/init.lua" ] && ! leaf_ran \
  && ok "macOS dry-run reports the install and leaf rex install, writes and runs nothing" \
  || bad "macOS dry-run reports the install and leaf rex install, writes and runs nothing"
mac --check
[ "$RC" = 3 ] && ok "macOS --check exits 3 when leaf is not installed" || bad "macOS --check exits 3 when leaf is not installed"
mac --apply
if [ "$RC" = 0 ] && [ "$(sha "$DST")" = "$MAC_BINARY_SHA" ] && [ "$(cat "$LEAF_CALLS")" = "leaf rex install LEAF_REX=$REXSTUB" ] \
  && grep -Fxq -- '-- >>> leaf >>>' "$CONFIG" && has "ran $DST rex install" && [ -z "$(ls -A "$LINKDIR")" ]; then
  ok "macOS --apply installs the darwin pin and runs leaf rex install once (with the dotfiles' Rex CLI)"
else bad "macOS --apply installs the darwin pin and runs leaf rex install once (with the dotfiles' Rex CLI)"; fi
mv "$REL/leaf-aarch64-apple-darwin.tar.gz" "$REL/away" || die mv
mac --apply
[ "$RC" = 0 ] && has "already installed" && has "already in $CONFIG" && [ "$(wc -l < "$LEAF_CALLS" | tr -d ' ')" = 1 ] \
  && ok "macOS --apply never reruns leaf rex install when the block is present (and downloads nothing)" \
  || bad "macOS --apply never reruns leaf rex install when the block is present (and downloads nothing)"
mv "$REL/away" "$REL/leaf-aarch64-apple-darwin.tar.gz" || die mv
mac --check
[ "$RC" = 0 ] && has "matches the pinned 9.9.9 build" && has "already in $CONFIG" && [ "$(wc -l < "$LEAF_CALLS" | tr -d ' ')" = 1 ] \
  && ok "macOS --check passes and reports the block without running leaf" \
  || bad "macOS --check passes and reports the block without running leaf"
for marker in '-- >>> leaf >>>' '-- <<< leaf <<<'; do
  fresh; rex_config_with "-- dotfiles init.lua

$marker
"
  before="$(sha "$CONFIG")"
  mac --apply
  [ "$RC" = 1 ] && ! leaf_ran && has "malformed" && [ "$(sha "$CONFIG")" = "$before" ] && ! has "already in" \
    && ok "macOS --apply refuses to run leaf rex install over a lone '$marker' marker" \
    || bad "macOS --apply refuses to run leaf rex install over a lone '$marker' marker"
  mac --check
  [ "$RC" = 1 ] && has "malformed" && ok "macOS --check fails on a lone '$marker' marker" \
    || bad "macOS --check fails on a lone '$marker' marker"
done
fresh; rex_config_with "-- dotfiles init.lua

-- >>> leaf >>>
-- Managed by \`leaf rex install\`; \`leaf rex uninstall\` removes it.
-- plugin: 0123456789abcdef
dofile(\"$HOMEDIR/.config/rex/plugins/leaf/init.lua\").setup({ bin = { \"/tmp/other-leaf\" } })
-- open: idle
-- <<< leaf <<<
"
mac --apply
[ "$RC" = 1 ] && ! leaf_ran && has "malformed" \
  && ok "macOS --apply treats a block naming another leaf as malformed (same rules as ./dot rex config)" \
  || bad "macOS --apply treats a block naming another leaf as malformed (same rules as ./dot rex config)"

# Leaf writes init.lua and plugins/leaf/init.lua with plain writes that follow
# links, and reads an unreadable or non-UTF-8 init.lua as empty.
preflight() {  # preflight <name> <setup-command...>: leaf rex install must not run
  local name="$1"; shift
  fresh; rex_config_with '-- dotfiles init.lua
'
  "$@" || die "preflight setup: $name"
  mac --apply
  [ "$RC" = 1 ] && ! leaf_ran && ! grep -Fq 'leaf >>>' "$TMP/outside.lua" 2>/dev/null \
    && ok "macOS --apply refuses leaf rex install when $name" \
    || bad "macOS --apply refuses leaf rex install when $name"
}
outside() { printf -- '-- outside\n' > "$TMP/outside.lua"; }
p_plugin_link() { outside && mkdir -p "$HOMEDIR/.config/rex/plugins/leaf" && ln -s "$TMP/outside.lua" "$HOMEDIR/.config/rex/plugins/leaf/init.lua"; }
p_plugins_dir_link() { mkdir -p "$TMP/outside-dir/leaf" && ln -s "$TMP/outside-dir" "$HOMEDIR/.config/rex/plugins"; }
p_leaf_dir_link() { mkdir -p "$TMP/outside-dir" "$HOMEDIR/.config/rex/plugins" && ln -s "$TMP/outside-dir" "$HOMEDIR/.config/rex/plugins/leaf"; }
p_plugin_hardlink() { outside && mkdir -p "$HOMEDIR/.config/rex/plugins/leaf" && ln "$TMP/outside.lua" "$HOMEDIR/.config/rex/plugins/leaf/init.lua"; }
p_init_hardlink() { rm -f "$TMP/outside.lua" && ln "$CONFIG" "$TMP/outside.lua"; }
p_config_dir_link() { mkdir -p "$TMP/outside-rex" && mv "$CONFIG" "$TMP/outside-rex/init.lua" && rmdir "$HOMEDIR/.config/rex" && ln -s "$TMP/outside-rex" "$HOMEDIR/.config/rex"; }
p_not_utf8() { printf -- '-- \377\n' > "$CONFIG"; }
p_unreadable() { chmod 000 "$CONFIG"; }
p_plugin_dir_is_file() { mkdir -p "$HOMEDIR/.config/rex" && printf 'x\n' > "$HOMEDIR/.config/rex/plugins"; }
preflight "plugins/leaf/init.lua is a symlink" p_plugin_link
preflight "plugins is a symlink" p_plugins_dir_link
preflight "plugins/leaf is a symlink" p_leaf_dir_link
preflight "plugins/leaf/init.lua has another hard link" p_plugin_hardlink
preflight "init.lua has another hard link" p_init_hardlink
preflight "the Rex config directory is a symlink" p_config_dir_link
preflight "init.lua is not valid UTF-8" p_not_utf8
[ "$(od -An -c "$CONFIG" | tr -d ' \n')" = '--377\n' ] && ok "a non-UTF-8 init.lua is left byte-for-byte alone" \
  || bad "a non-UTF-8 init.lua is left byte-for-byte alone"
if [ "$REAL_UID" != 0 ]; then
  preflight "init.lua is unreadable" p_unreadable
  chmod 644 "$CONFIG"
fi
preflight "plugins is a file" p_plugin_dir_is_file

# Non-regular init.lua: refused before anything opens it (a FIFO would block).
for kind in fifo directory; do
  fresh; mkdir -p "$HOMEDIR/.config/rex"
  if [ "$kind" = fifo ]; then mkfifo "$CONFIG" || die mkfifo; else mkdir "$CONFIG" || die mkdir; fi
  mac --apply
  [ "$RC" = 1 ] && ! leaf_ran && has "not a regular file" \
    && ok "macOS --apply refuses an init.lua that is a $kind, without opening it" \
    || bad "macOS --apply refuses an init.lua that is a $kind, without opening it"
  mac --check
  [ "$RC" = 1 ] && has "not a regular file" && ok "macOS --check fails on an init.lua that is a $kind" \
    || bad "macOS --check fails on an init.lua that is a $kind"
  perl -e 'alarm shift @ARGV; exec @ARGV' 20 perl "$ROOT/scripts/lib/leaf-rex-block.pl" classify "$CONFIG" "$HOMEDIR/.config/rex" "$HOMEDIR" > "$OUT" 2>&1
  RC=$?
  [ "$RC" = 13 ] && ok "the classifier reports a $kind as unreadable (13), never as having no marker" \
    || bad "the classifier reports a $kind as unreadable (13), never as having no marker (got $RC)"
done
fresh; mac --apply
[ "$RC" = 0 ] && [ "$(sha "$DST")" = "$MAC_BINARY_SHA" ] && ! leaf_ran && has "./dot rex config --apply" && [ ! -e "$CONFIG" ] \
  && ok "macOS --apply skips leaf rex install until the dotfiles Rex config exists" \
  || bad "macOS --apply skips leaf rex install until the dotfiles Rex config exists"
fresh; rex_config_with '-- dotfiles init.lua
'
TEST_REX_BIN="" STUB_OS=Darwin STUB_ARCH=arm64 run --apply
[ "$RC" = 0 ] && ! leaf_ran && has "Rex is not installed" && [ "$(sha "$DST")" = "$MAC_BINARY_SHA" ] \
  && ok "macOS --apply skips leaf rex install when Rex is not installed" \
  || bad "macOS --apply skips leaf rex install when Rex is not installed"
fresh; rex_config_with '-- dotfiles init.lua
'
STUB_LEAF_REX_FAIL=1 mac --apply
[ "$RC" = 1 ] && has "leaf rex install failed" && ! grep -Fq 'leaf >>>' "$CONFIG" \
  && ok "macOS --apply reports a failed leaf rex install as a failure" \
  || bad "macOS --apply reports a failed leaf rex install as a failure"
fresh; mkdir -p "$HOMEDIR/.config/rex"; printf -- '-- elsewhere\n' > "$TMP/elsewhere.lua"; ln -s "$TMP/elsewhere.lua" "$CONFIG"
mac --apply
[ "$RC" = 1 ] && ! leaf_ran && [ "$(cat "$TMP/elsewhere.lua")" = '-- elsewhere' ] && has "symlink" \
  && ok "macOS --apply never lets leaf rex install write through a symlinked Rex config" \
  || bad "macOS --apply never lets leaf rex install write through a symlinked Rex config"
fresh; rex_config_with '-- dotfiles init.lua
'
mkdir -p "$HOMEDIR/.local/bin"; printf '#!/bin/sh\n# hand install\n' > "$DST"; chmod 755 "$DST"; before="$(sha "$DST")"
mac --apply
[ "$RC" = 1 ] && [ "$(sha "$DST")" = "$before" ] && ! leaf_ran \
  && ok "macOS --apply refuses a differing binary without --force and runs nothing" \
  || bad "macOS --apply refuses a differing binary without --force and runs nothing"
mac --apply --force
backup="$(find "$HOMEDIR/.local/state/dotfiles/leaf-backups" -type f -name leaf 2>/dev/null | head -1)"
[ "$RC" = 0 ] && [ "$(sha "$DST")" = "$MAC_BINARY_SHA" ] && [ -n "$backup" ] && [ "$(sha "$backup")" = "$before" ] \
  && ok "macOS --apply --force backs up a differing binary, then installs the pin" \
  || bad "macOS --apply --force backs up a differing binary, then installs the pin"
fresh; STUB_OS=Darwin STUB_ARCH=x86_64 run --apply
[ "$RC" = 1 ] && has "no pinned leaf build for macOS x86_64" && [ -z "$(home_files)" ] \
  && ok "macOS on Intel is refused" || bad "macOS on Intel is refused"

cat "$LEAF_CALLS" "$TMP/leaf-calls-all" 2>/dev/null | grep -q 'agent' && bad "leaf agent setup is never run" || ok "leaf agent setup is never run"

# --- the real pin file is well formed ----------------------------------------
pins="$ROOT/config/leaf/release.pins"
version="$(sed -n 's/^LEAF_VERSION=//p' "$pins")"
if grep -Eq '^LEAF_VERSION=[0-9]+\.[0-9]+\.[0-9]+$' "$pins" \
  && grep -Fxq "LEAF_RELEASE_URL=https://github.com/DeepanshuMishraa/leaf/releases/download/v$version" "$pins" \
  && [ "$(grep -Ec '^LEAF_(DARWIN_ARM64|LINUX_X86_64)_(ARCHIVE|BINARY)_SHA256=[0-9a-f]{64}$' "$pins")" = 4 ] \
  && grep -Fxq 'LEAF_DARWIN_ARM64_ARCHIVE=leaf-aarch64-apple-darwin.tar.gz' "$pins" \
  && grep -Fxq 'LEAF_LINUX_X86_64_ARCHIVE=leaf-x86_64-unknown-linux-gnu.tar.gz' "$pins"; then
  ok "the committed release.pins pins an https release URL for its version and full sha256 checksums"
else bad "the committed release.pins pins an https release URL for its version and full sha256 checksums"; fi
if git -C "$ROOT" ls-files config/leaf | grep -iE '(^|/)\.env|\.env($|\.)|secret|credential|\.pem$|id_rsa' >/dev/null; then
  bad "no tracked leaf file looks secret-sensitive to ./dot doctor"
else ok "no tracked leaf file looks secret-sensitive to ./dot doctor"; fi

echo
echo "leaf tests: $pass passed, $failn failed"
[ "$failn" -eq 0 ]
