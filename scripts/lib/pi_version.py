from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

PACKAGE = "@earendil-works/pi-coding-agent"
_RELEASE = re.compile(r"([0-9]{1,6})\.([0-9]{1,6})\.([0-9]{1,6})")
_GLOBAL_CLI = re.compile(r"(/.*)/lib/node_modules/" + re.escape(PACKAGE) + r"/dist/(?:bundle/)?cli\.js")


class NotNpmLayout(ValueError):
    """The pi executable is not a supported global npm install."""


class MetadataUnavailable(ValueError):
    """A global npm install, but its package.json version cannot be read."""


def parse(version: object) -> tuple[int, int, int]:
    match = _RELEASE.fullmatch(version) if isinstance(version, str) else None
    if match is None:
        raise ValueError(f"not a release version: {version!r}")
    major, minor, patch = (int(part) for part in match.groups())
    return major, minor, patch


def at_least(installed: str, minimum: str) -> bool:
    return parse(installed) >= parse(minimum)


def require(installed: str, minimum: str) -> None:
    try:
        ok = at_least(installed, minimum)
    except ValueError:
        parse(minimum)
        raise ValueError(f"Pi version {installed!r} is not a release version (minimum {minimum}); "
                         "run `pi update --self` (or ./dot update)") from None
    if not ok:
        raise ValueError(f"Pi {installed} is older than the minimum {minimum}; "
                         "run `pi update --self` (or ./dot update)")


def package_root(pi_path: str) -> Path:
    def refuse(detail: str) -> NotNpmLayout:
        return NotNpmLayout(f"{pi_path} is not a global npm install of {PACKAGE} ({detail})")

    if not os.path.isabs(pi_path):
        raise refuse("not an absolute path")
    if not (os.path.isfile(pi_path) and os.access(pi_path, os.X_OK)):
        raise refuse("not an executable file")
    resolved = os.path.realpath(pi_path)
    match = _GLOBAL_CLI.fullmatch(resolved)
    if match is None or "/node_modules/" in match[1] + "/" or any(
            part in resolved for part in ("/.vite-plus/", "/.pnpm/")):
        raise refuse(f"resolves to {resolved}")
    prefix = match[1]
    if os.path.realpath(os.path.dirname(pi_path)) != prefix + "/bin":
        raise refuse(f"not in the install's bin directory {prefix}/bin")
    return Path(prefix) / "lib/node_modules" / PACKAGE


def installed_version(pi_path: str) -> str:
    root = package_root(pi_path)
    manifest = root / "package.json"

    def refuse(detail: str) -> NotNpmLayout:
        return NotNpmLayout(f"{pi_path} is not a global npm install of {PACKAGE} ({manifest} {detail})")

    try:
        metadata = json.loads(manifest.read_text())
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise refuse(f"cannot be read: {error}") from None
    if not isinstance(metadata, dict):
        raise refuse("is not a JSON object")
    if metadata.get("name") != PACKAGE:
        raise refuse(f"names {metadata.get('name')!r}")
    version = metadata.get("version")
    try:
        parse(version)
    except ValueError:
        raise MetadataUnavailable(f"{manifest} version {version!r} is not a release version") from None
    return version


def _main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[0] != "installed-version":
        print("usage: pi_version.py installed-version <absolute-pi-path>", file=sys.stderr)
        return 2
    try:
        print(installed_version(argv[1]))
    except NotNpmLayout as error:
        print(error, file=sys.stderr)
        return 3
    except MetadataUnavailable as error:
        print(error, file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    sys.exit(_main(sys.argv[1:]))
