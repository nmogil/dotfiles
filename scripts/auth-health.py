#!/usr/bin/env python3
from __future__ import annotations

import argparse
from collections.abc import Sequence
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
from typing import Any
from urllib.parse import urlsplit

DEFAULT_TRANSIENT_DIR = "/run/systemd/transient"
DEFAULT_CLI_TIMEOUT = 5.0
EXPIRY_KEYS = ("tokensExpireAt", "expiresAt", "expires_at", "expires")
PI_EXPIRY_KEYS = ("expires", "expiresAt", "expires_at")
GH_ACCOUNT_RE = re.compile(r"Logged in to [^\s]+ account ([A-Za-z0-9_.-]+)")
SAFE_HANDLE_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
SECRET_LIKE_PREFIXES = ("gho_", "ghp_", "ghu_", "ghs_", "ghr_", "sk-", "vcp_", "xox", "bearer")


def default_agent_dir() -> Path:
    configured = os.environ.get("PI_CODING_AGENT_DIR")
    if configured:
        return Path(configured)
    return Path.home() / ".pi" / "agent"


def default_transient_dirs(*, uid: int | None = None) -> list[Path]:
    configured = os.environ.get("DOTFILES_TRANSIENT_UNIT_DIR")
    if configured:
        return [Path(configured)]
    dirs = [Path(DEFAULT_TRANSIENT_DIR)]
    current_uid = os.getuid() if uid is None and hasattr(os, "getuid") else uid
    if current_uid is not None:
        dirs.append(Path(f"/run/user/{current_uid}/systemd/transient"))
    return dirs


def parse_timestamp(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        numeric = float(value)
        if not math.isfinite(numeric):
            return None
        return numeric / 1000.0 if numeric > 1e12 else numeric
    if isinstance(value, str) and value.strip():
        text = value.strip()
        try:
            numeric = float(text)
            if not math.isfinite(numeric):
                return None
            return numeric / 1000.0 if numeric > 1e12 else numeric
        except ValueError:
            pass
        try:
            normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
            parsed = datetime.fromisoformat(normalized)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            ts = parsed.timestamp()
            return ts if math.isfinite(ts) else None
        except ValueError:
            return None
    return None


def sanitize_provider_name(name: str) -> str:
    cleaned = name.split("|", 1)[0].split("?", 1)[0].split("#", 1)[0].strip()
    return cleaned or "unknown"


def sanitize_mcp_server_key(raw_key: str) -> str:
    prefix = raw_key.split("|", 1)[0].strip()
    if "://" in prefix:
        parsed = urlsplit(prefix)
        host = parsed.hostname or ""
        return host or "unknown"
    cleaned = prefix.split("?", 1)[0].split("#", 1)[0].strip()
    return cleaned or "unknown"


def sanitize_account_handle(raw: str | None) -> str | None:
    if not raw:
        return None
    candidate = raw.strip()
    if not SAFE_HANDLE_RE.match(candidate):
        return None
    lowered = candidate.lower()
    if any(lowered.startswith(prefix) for prefix in SECRET_LIKE_PREFIXES):
        return None
    return candidate


def check_pi_auth(auth_path: Path, *, now: float | None = None) -> dict[str, Any]:
    try:
        if not auth_path.exists():
            return {"status": "absent", "entries": []}
        data = json.loads(auth_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {"status": "error", "error": "unreadable_or_invalid_json", "entries": []}
    if not isinstance(data, dict):
        return {"status": "error", "error": "unexpected_format", "entries": []}

    current = time.time() if now is None else now
    entries: list[dict[str, Any]] = []
    has_expired = False

    for provider, entry in sorted(data.items()):
        if not isinstance(entry, dict):
            continue
        expiry: float | None = None
        for key in PI_EXPIRY_KEYS:
            if key in entry:
                expiry = parse_timestamp(entry.get(key))
                if expiry is not None:
                    break
        if expiry is None:
            continue
        label = sanitize_provider_name(str(provider))
        if expiry < current:
            has_expired = True
            entries.append(
                {
                    "provider": label,
                    "status": "expired",
                    "hours_expired": round((current - expiry) / 3600.0, 1),
                }
            )
        else:
            entries.append(
                {
                    "provider": label,
                    "status": "valid",
                    "hours_remaining": round((expiry - current) / 3600.0, 1),
                }
            )

    return {
        "status": "expired" if has_expired else "ok",
        "entries": entries,
    }


def extract_mcp_expiry(entry: dict[str, Any], tokens: dict[str, Any] | None) -> float | None:
    for container in (entry, tokens):
        if not isinstance(container, dict):
            continue
        for key in EXPIRY_KEYS:
            if key in container:
                parsed = parse_timestamp(container.get(key))
                if parsed is not None:
                    return parsed
    return None


def has_non_empty_str(container: dict[str, Any] | None, keys: tuple[str, ...]) -> bool:
    if not isinstance(container, dict):
        return False
    for key in keys:
        value = container.get(key)
        if isinstance(value, str) and value.strip():
            return True
    return False


def check_mcp_auth(mcp_auth_path: Path, *, now: float | None = None) -> dict[str, Any]:
    try:
        if not mcp_auth_path.exists():
            return {"status": "absent", "entries": []}
        data = json.loads(mcp_auth_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return {"status": "error", "error": "unreadable_or_invalid_json", "entries": []}
    if not isinstance(data, dict):
        return {"status": "error", "error": "unexpected_format", "entries": []}

    current = time.time() if now is None else now
    entries: list[dict[str, Any]] = []
    has_issue = False

    for raw_key, entry in sorted(data.items()):
        if not isinstance(entry, dict):
            continue
        server = sanitize_mcp_server_key(str(raw_key))
        tokens = entry.get("tokens")
        tokens_dict = tokens if isinstance(tokens, dict) else None
        has_tokens = has_non_empty_str(tokens_dict, ("access_token", "accessToken", "token")) or has_non_empty_str(
            entry, ("access_token", "accessToken", "token")
        )
        has_refresh = has_non_empty_str(tokens_dict, ("refresh_token", "refreshToken", "refresh")) or has_non_empty_str(
            entry, ("refresh_token", "refreshToken", "refresh")
        )

        if not has_tokens:
            has_issue = True
            entries.append(
                {
                    "server": server,
                    "status": "unauthenticated",
                    "has_tokens": False,
                    "has_refresh_token": has_refresh,
                }
            )
            continue

        expiry = extract_mcp_expiry(entry, tokens_dict)
        if expiry is not None and expiry < current:
            if not has_refresh:
                has_issue = True
            entries.append(
                {
                    "server": server,
                    "status": "expired_refreshable" if has_refresh else "expired_no_refresh",
                    "has_tokens": True,
                    "has_refresh_token": has_refresh,
                    "hours_expired": round((current - expiry) / 3600.0, 1),
                }
            )
        else:
            record: dict[str, Any] = {
                "server": server,
                "status": "valid",
                "has_tokens": True,
                "has_refresh_token": has_refresh,
            }
            if expiry is not None:
                record["hours_remaining"] = round((expiry - current) / 3600.0, 1)
            entries.append(record)

    return {
        "status": "issues" if has_issue else "ok",
        "entries": entries,
    }


def check_gh_cli(*, timeout: float = DEFAULT_CLI_TIMEOUT) -> dict[str, Any]:
    if shutil.which("gh") is None:
        return {"status": "absent", "account": None}
    try:
        result = subprocess.run(
            ["gh", "auth", "status"],
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "account": None}
    except OSError:
        return {"status": "error", "account": None}

    if result.returncode != 0:
        return {"status": "unauthenticated", "account": None}

    combined = "\n".join(part for part in (result.stdout, result.stderr) if part)
    match = GH_ACCOUNT_RE.search(combined)
    account = sanitize_account_handle(match.group(1)) if match else None
    return {"status": "authenticated", "account": account}


def check_vercel_cli(*, timeout: float = DEFAULT_CLI_TIMEOUT) -> dict[str, Any]:
    if shutil.which("vercel") is None:
        return {"status": "absent", "account": None}
    try:
        result = subprocess.run(
            ["vercel", "whoami"],
            capture_output=True,
            text=True,
            timeout=timeout,
            stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return {"status": "timeout", "account": None}
    except OSError:
        return {"status": "error", "account": None}

    if result.returncode != 0:
        return {"status": "unauthenticated", "account": None}

    lines = [
        line.strip()
        for line in result.stdout.splitlines()
        if line.strip() and not line.strip().startswith(("Vercel CLI", ">"))
    ]
    account = sanitize_account_handle(lines[-1]) if lines else None
    return {"status": "authenticated", "account": account}


def check_transient_timers(
    transient_dir: Path | Sequence[Path],
    *,
    platform: str = sys.platform,
) -> dict[str, Any]:
    if not platform.startswith("linux"):
        return {"status": "skipped", "reason": "non-linux", "timers": []}
    dirs = [transient_dir] if isinstance(transient_dir, Path) else list(transient_dir)
    found: set[str] = set()
    unreadable = False
    for directory in dirs:
        try:
            if not directory.exists():
                continue
            for path in directory.glob("*.timer"):
                if path.is_file():
                    found.add(path.name)
        except OSError:
            unreadable = True
    timers = sorted(found)
    if timers:
        result: dict[str, Any] = {"status": "warn", "timers": timers}
        if unreadable:
            result["error"] = "partial_unreadable"
        return result
    if unreadable:
        return {"status": "warn", "error": "unreadable", "timers": []}
    return {"status": "ok", "timers": []}


def collect_report(
    *,
    agent_dir: Path,
    transient_dir: Path | Sequence[Path],
    platform: str = sys.platform,
    cli_timeout: float = DEFAULT_CLI_TIMEOUT,
    offline: bool = False,
    now: float | None = None,
) -> dict[str, Any]:
    pi_auth = check_pi_auth(agent_dir / "auth.json", now=now)
    mcp_auth = check_mcp_auth(agent_dir / "mcp-auth.json", now=now)
    if offline:
        cli_checks = {
            "gh": {"status": "skipped", "reason": "offline", "account": None},
            "vercel": {"status": "skipped", "reason": "offline", "account": None},
        }
    else:
        cli_checks = {
            "gh": check_gh_cli(timeout=cli_timeout),
            "vercel": check_vercel_cli(timeout=cli_timeout),
        }
    transient_timers = check_transient_timers(transient_dir, platform=platform)

    auth_issues = 0
    warnings = 0

    if pi_auth["status"] == "error":
        auth_issues += 1
        warnings += 1
    else:
        expired_pi = sum(1 for entry in pi_auth["entries"] if entry["status"] == "expired")
        auth_issues += expired_pi
        warnings += expired_pi

    if mcp_auth["status"] == "error":
        auth_issues += 1
        warnings += 1
    else:
        strict_bad_mcp = sum(
            1
            for entry in mcp_auth["entries"]
            if entry["status"] in ("expired_no_refresh", "unauthenticated")
        )
        auth_issues += strict_bad_mcp
        warnings += strict_bad_mcp

    for cli_result in cli_checks.values():
        if cli_result["status"] in ("unauthenticated", "error"):
            auth_issues += 1
            warnings += 1
        elif cli_result["status"] == "timeout":
            warnings += 1

    if transient_timers["status"] == "warn":
        warnings += 1

    return {
        "ok": warnings == 0,
        "strict_ok": auth_issues == 0,
        "warnings": warnings,
        "auth_issues": auth_issues,
        "platform": platform,
        "checks": {
            "pi_auth": pi_auth,
            "mcp_auth": mcp_auth,
            "cli": cli_checks,
            "transient_timers": transient_timers,
        },
    }


def format_report_lines(report: dict[str, Any]) -> list[str]:
    lines: list[str] = []
    checks = report["checks"]

    pi_auth = checks["pi_auth"]
    if pi_auth["status"] == "absent":
        lines.append("SKIP  Pi OAuth: auth.json not present")
    elif pi_auth["status"] == "error":
        lines.append("WARN  Pi OAuth: could not read or parse auth.json")
    else:
        entries = pi_auth["entries"]
        expired = [entry for entry in entries if entry["status"] == "expired"]
        if expired:
            summary = ", ".join(f"{e['provider']} ({e['hours_expired']}h ago)" for e in expired)
            lines.append(f"WARN  Pi OAuth expired: {summary} (re-auth or rely on model-fallback)")
        elif entries:
            lines.append(f"PASS  Pi OAuth: {len(entries)}/{len(entries)} OAuth entries unexpired")
        else:
            lines.append("PASS  Pi OAuth: auth.json has no expiring OAuth entries")

    mcp_auth = checks["mcp_auth"]
    if mcp_auth["status"] == "absent":
        lines.append("SKIP  MCP OAuth: mcp-auth.json not present")
    elif mcp_auth["status"] == "error":
        lines.append("WARN  MCP OAuth: could not read or parse mcp-auth.json")
    else:
        entries = mcp_auth["entries"]
        valid_count = sum(1 for entry in entries if entry["status"] == "valid")
        refreshable = [entry for entry in entries if entry["status"] == "expired_refreshable"]
        issues = [entry for entry in entries if entry["status"] in ("expired_no_refresh", "unauthenticated")]
        if not entries:
            lines.append("PASS  MCP OAuth: mcp-auth.json has no entries")
        elif not issues and not refreshable:
            lines.append(f"PASS  MCP OAuth: {valid_count}/{len(entries)} entries authenticated and unexpired")
        else:
            if valid_count > 0:
                lines.append(f"PASS  MCP OAuth: {valid_count}/{len(entries)} entries valid")
            for entry in refreshable:
                lines.append(
                    f"INFO  MCP OAuth {entry['server']}: expired {entry['hours_expired']}h ago, refreshable"
                )
            for entry in issues:
                server = entry["server"]
                status = entry["status"]
                if status == "expired_no_refresh":
                    lines.append(
                        f"WARN  MCP OAuth {server}: expired {entry['hours_expired']}h ago, no refresh token"
                    )
                elif status == "unauthenticated":
                    lines.append(f"WARN  MCP OAuth {server}: unauthenticated (has_tokens=false)")

    for cli_name, cli_result in checks["cli"].items():
        status = cli_result["status"]
        account = cli_result.get("account")
        if status == "absent":
            lines.append(f"SKIP  {cli_name} CLI: not installed")
        elif status == "skipped":
            lines.append(f"SKIP  {cli_name} CLI: skipped (--offline)")
        elif status == "authenticated":
            suffix = f" ({account})" if account else ""
            lines.append(f"PASS  {cli_name} CLI: authenticated{suffix}")
        elif status == "unauthenticated":
            lines.append(f"WARN  {cli_name} CLI: not authenticated")
        elif status == "timeout":
            lines.append(f"WARN  {cli_name} CLI: auth check timed out")
        else:
            lines.append(f"WARN  {cli_name} CLI: auth check failed")

    transient = checks["transient_timers"]
    if transient["status"] == "skipped":
        lines.append("SKIP  transient systemd timers: non-Linux host")
    elif transient["status"] == "ok":
        lines.append("PASS  transient systemd timers: none active")
    elif transient.get("timers"):
        names = ", ".join(transient["timers"])
        lines.append(
            f"WARN  transient systemd timers active (vanish on reboot): {names}"
        )
    else:
        lines.append("WARN  transient systemd timers: could not inspect directory")

    return lines


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Read-only check of Pi/MCP OAuth expiry, optional CLI auth, and Linux transient systemd timers."
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Exit 1 when expired, unauthenticated, or unreadable auth is detected.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="emit_json",
        help="Emit machine-readable JSON without any secret values.",
    )
    parser.add_argument(
        "--offline",
        action="store_true",
        help="Skip network CLI checks (gh auth status, vercel whoami).",
    )
    parser.add_argument(
        "--agent-dir",
        type=Path,
        default=None,
        help="Override Pi agent directory (default: $PI_CODING_AGENT_DIR or ~/.pi/agent).",
    )
    parser.add_argument(
        "--transient-dir",
        type=Path,
        default=None,
        help="Override systemd transient unit directory on Linux (default: $DOTFILES_TRANSIENT_UNIT_DIR, or system + user transient dirs).",
    )
    parser.add_argument(
        "--cli-timeout",
        type=float,
        default=DEFAULT_CLI_TIMEOUT,
        help=f"Timeout in seconds for optional CLI checks (default: {DEFAULT_CLI_TIMEOUT}).",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    agent_dir = args.agent_dir if args.agent_dir is not None else default_agent_dir()
    transient_dirs: list[Path] = (
        [args.transient_dir] if args.transient_dir is not None else default_transient_dirs()
    )

    report = collect_report(
        agent_dir=agent_dir,
        transient_dir=transient_dirs,
        cli_timeout=args.cli_timeout,
        offline=args.offline,
    )

    if args.emit_json:
        print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    else:
        for line in format_report_lines(report):
            print(line)

    if args.strict and not report["strict_ok"]:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
