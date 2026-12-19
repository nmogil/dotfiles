#!/usr/bin/env python3
from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "auth-health.py"
DOT = ROOT / "dot"


def load_module():
    spec = importlib.util.spec_from_file_location("auth_health", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


AUTH_HEALTH = load_module()


def make_executable(path: Path, body: str) -> None:
    path.write_text(body, encoding="utf-8")
    path.chmod(0o755)


class AuthHealthUnitTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.agent_dir = self.root / "agent"
        self.agent_dir.mkdir()
        self.transient_dir = self.root / "transient"
        self.transient_dir.mkdir()
        self.bin_dir = self.root / "bin"
        self.bin_dir.mkdir()

    def base_env(self, *, include_system_path: bool = False) -> dict[str, str]:
        path_value = str(self.bin_dir)
        if include_system_path:
            path_value = f"{self.bin_dir}{os.pathsep}{os.environ['PATH']}"
        return {
            "PATH": path_value,
            "HOME": str(self.root),
            "PI_CODING_AGENT_DIR": str(self.agent_dir),
            "DOTFILES_TRANSIENT_UNIT_DIR": str(self.transient_dir),
        }

    def run_cli(self, *args: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, str(SCRIPT), *args],
            capture_output=True,
            text=True,
            env=env or self.base_env(),
        )

    def test_absent_files_and_absent_clis_pass_strict(self) -> None:
        result = self.run_cli("--strict", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["ok"])
        self.assertTrue(payload["strict_ok"])
        self.assertEqual(payload["checks"]["pi_auth"]["status"], "absent")
        self.assertEqual(payload["checks"]["mcp_auth"]["status"], "absent")
        self.assertEqual(payload["checks"]["cli"]["gh"]["status"], "absent")
        self.assertEqual(payload["checks"]["cli"]["vercel"]["status"], "absent")

    def test_pi_auth_valid_and_expired_without_leaking_secrets(self) -> None:
        now = 1_750_000_000.0
        secrets = [
            "SECRET_ACCESS_TOKEN_ALPHA",
            "SECRET_REFRESH_TOKEN_BETA",
            "SECRET_API_KEY_GAMMA",
            "acct_secret_id_999",
        ]
        (self.agent_dir / "auth.json").write_text(
            json.dumps(
                {
                    "provider-expired-ms": {
                        "type": "oauth",
                        "access": secrets[0],
                        "refresh": secrets[1],
                        "expires": int((now - 5400) * 1000),
                        "accountId": secrets[3],
                    },
                    "provider-expired-sec": {
                        "type": "oauth",
                        "access": "SECRET_ACCESS_TWO",
                        "expiresAt": int(now - 7200),
                    },
                    "provider-valid": {
                        "type": "oauth",
                        "access": "SECRET_ACCESS_VALID",
                        "expires": int((now + 3600) * 1000),
                    },
                    "provider-apikey": {
                        "type": "api_key",
                        "key": secrets[2],
                    },
                }
            ),
            encoding="utf-8",
        )

        result = AUTH_HEALTH.check_pi_auth(self.agent_dir / "auth.json", now=now)
        self.assertEqual(result["status"], "expired")
        by_provider = {entry["provider"]: entry for entry in result["entries"]}
        self.assertEqual(set(by_provider.keys()), {"provider-expired-ms", "provider-expired-sec", "provider-valid"})
        self.assertEqual(by_provider["provider-expired-ms"]["status"], "expired")
        self.assertEqual(by_provider["provider-expired-ms"]["hours_expired"], 1.5)
        self.assertEqual(by_provider["provider-expired-sec"]["hours_expired"], 2.0)
        self.assertEqual(by_provider["provider-valid"]["status"], "valid")

        serialized = json.dumps(result)
        for secret in (*secrets, "SECRET_ACCESS_TWO", "SECRET_ACCESS_VALID"):
            self.assertNotIn(secret, serialized)

    def test_mcp_auth_classifications_and_sanitization(self) -> None:
        now = 1_750_000_000.0
        secrets = [
            "MCP_QUERY_SECRET_111",
            "MCP_ACCESS_SECRET_222",
            "MCP_REFRESH_SECRET_333",
            "MCP_CLIENT_SECRET_444",
            "MCP_OAUTH_STATE_555",
            "MCP_VERIFIER_666",
            "url_user_secret",
            "url_pass_secret",
        ]
        (self.agent_dir / "mcp-auth.json").write_text(
            json.dumps(
                {
                    f"mcp__demo|https://mcp.example.com/v1?api_key={secrets[0]}": {
                        "serverUrl": f"https://mcp.example.com/v1?api_key={secrets[0]}",
                        "oauthState": secrets[4],
                        "codeVerifier": secrets[5],
                        "tokens": {
                            "access_token": secrets[1],
                            "expires_in": 3600,
                        },
                        "tokensExpireAt": int((now - 10800) * 1000),
                    },
                    "mcp__widgets|https://widgets.example.com": {
                        "clientInformation": {"client_secret": secrets[3]},
                        "tokens": {
                            "access_token": secrets[1],
                            "refresh_token": secrets[2],
                        },
                        "expiresAt": int(now - 3600),
                    },
                    "mcp__analytics|https://analytics.example.com": {
                        "oauthState": secrets[4],
                        "codeVerifier": secrets[5],
                    },
                    f"https://{secrets[6]}:{secrets[7]}@docs.example.com/mcp?token={secrets[0]}": {
                        "tokens": {
                            "access_token": secrets[1],
                            "refresh_token": secrets[2],
                            "expires_at": int(now + 7200),
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

        result = AUTH_HEALTH.check_mcp_auth(self.agent_dir / "mcp-auth.json", now=now)
        self.assertEqual(result["status"], "issues")
        by_server = {entry["server"]: entry for entry in result["entries"]}
        self.assertEqual(set(by_server.keys()), {"mcp__demo", "mcp__widgets", "mcp__analytics", "docs.example.com"})

        self.assertEqual(by_server["mcp__demo"]["status"], "expired_no_refresh")
        self.assertTrue(by_server["mcp__demo"]["has_tokens"])
        self.assertFalse(by_server["mcp__demo"]["has_refresh_token"])
        self.assertEqual(by_server["mcp__demo"]["hours_expired"], 3.0)

        self.assertEqual(by_server["mcp__widgets"]["status"], "expired_refreshable")
        self.assertTrue(by_server["mcp__widgets"]["has_tokens"])
        self.assertTrue(by_server["mcp__widgets"]["has_refresh_token"])
        self.assertEqual(by_server["mcp__widgets"]["hours_expired"], 1.0)

        self.assertEqual(by_server["mcp__analytics"]["status"], "unauthenticated")
        self.assertFalse(by_server["mcp__analytics"]["has_tokens"])

        self.assertEqual(by_server["docs.example.com"]["status"], "valid")
        self.assertTrue(by_server["docs.example.com"]["has_tokens"])

        report = {
            "ok": False,
            "strict_ok": False,
            "warnings": 3,
            "auth_issues": 3,
            "platform": "linux",
            "checks": {
                "pi_auth": {"status": "absent", "entries": []},
                "mcp_auth": result,
                "cli": {
                    "gh": {"status": "absent", "account": None},
                    "vercel": {"status": "absent", "account": None},
                },
                "transient_timers": {"status": "ok", "timers": []},
            },
        }
        rendered = "\n".join(AUTH_HEALTH.format_report_lines(report))
        self.assertIn("MCP OAuth mcp__demo: expired 3.0h ago, no refresh token", rendered)
        self.assertIn("MCP OAuth mcp__widgets: expired 1.0h ago, refreshable", rendered)
        self.assertIn("MCP OAuth mcp__analytics: unauthenticated (has_tokens=false)", rendered)

        combined = rendered + "\n" + json.dumps(result)
        for secret in secrets:
            self.assertNotIn(secret, combined)

    def test_cli_exit_codes_for_strict_vs_default(self) -> None:
        now = time.time()
        (self.agent_dir / "auth.json").write_text(
            json.dumps({"provider-a": {"expires": int((now - 3600) * 1000)}}),
            encoding="utf-8",
        )

        default_run = self.run_cli()
        self.assertEqual(default_run.returncode, 0, default_run.stdout + default_run.stderr)
        self.assertIn("WARN  Pi OAuth expired: provider-a", default_run.stdout)

        strict_run = self.run_cli("--strict")
        self.assertEqual(strict_run.returncode, 1, strict_run.stdout + strict_run.stderr)

    def test_malformed_json_triggers_strict_failure(self) -> None:
        (self.agent_dir / "auth.json").write_text("{not-json", encoding="utf-8")
        (self.agent_dir / "mcp-auth.json").write_text("[]", encoding="utf-8")

        default_run = self.run_cli("--json")
        self.assertEqual(default_run.returncode, 0)
        payload = json.loads(default_run.stdout)
        self.assertEqual(payload["checks"]["pi_auth"]["status"], "error")
        self.assertEqual(payload["checks"]["mcp_auth"]["status"], "error")
        self.assertFalse(payload["strict_ok"])

        strict_run = self.run_cli("--strict")
        self.assertEqual(strict_run.returncode, 1)

    def test_stubbed_gh_and_vercel_authenticated_never_leak_tokens(self) -> None:
        make_executable(
            self.bin_dir / "gh",
            "#!/bin/sh\n"
            "printf '%s\\n' \\\n"
            "  'github.com' \\\n"
            "  '  ✓ Logged in to github.com account octocat (/tmp/hosts.yml)' \\\n"
            "  '  - Active account: true' \\\n"
            "  '  - Token: gho_SUPER_SECRET_TOKEN_VALUE_12345'\n"
            "exit 0\n",
        )
        make_executable(
            self.bin_dir / "vercel",
            "#!/bin/sh\n"
            "echo 'Vercel CLI 41.0.0' >&2\n"
            "echo 'demo-user'\n"
            "exit 0\n",
        )

        result = self.run_cli("--strict", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["checks"]["cli"]["gh"], {"status": "authenticated", "account": "octocat"})
        self.assertEqual(payload["checks"]["cli"]["vercel"], {"status": "authenticated", "account": "demo-user"})
        self.assertNotIn("gho_SUPER_SECRET_TOKEN_VALUE_12345", result.stdout)

        text_run = self.run_cli()
        self.assertEqual(text_run.returncode, 0)
        self.assertIn("PASS  gh CLI: authenticated (octocat)", text_run.stdout)
        self.assertIn("PASS  vercel CLI: authenticated (demo-user)", text_run.stdout)
        self.assertNotIn("gho_SUPER_SECRET_TOKEN_VALUE_12345", text_run.stdout)

    def test_stubbed_cli_unauthenticated_and_timeout(self) -> None:
        make_executable(self.bin_dir / "gh", "#!/bin/sh\necho 'not logged in' >&2\nexit 1\n")
        make_executable(
            self.bin_dir / "vercel",
            f"#!/bin/sh\nexec \"{sys.executable}\" -c \"import time; time.sleep(2)\"\n",
        )

        result = self.run_cli("--cli-timeout", "0.15", "--json")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["checks"]["cli"]["gh"]["status"], "unauthenticated")
        self.assertEqual(payload["checks"]["cli"]["vercel"]["status"], "timeout")
        self.assertFalse(payload["strict_ok"])

        strict_run = self.run_cli("--cli-timeout", "0.15", "--strict")
        self.assertEqual(strict_run.returncode, 1)

    def test_transient_timers_linux_vs_macos(self) -> None:
        (self.transient_dir / "ephemeral-job.timer").write_text("[Timer]\n", encoding="utf-8")
        (self.transient_dir / "temp-watch.timer").write_text("[Timer]\n", encoding="utf-8")
        (self.transient_dir / "ephemeral-job.service").write_text("[Service]\n", encoding="utf-8")
        (self.transient_dir / "session-1.scope").write_text("[Scope]\n", encoding="utf-8")

        linux_res = AUTH_HEALTH.check_transient_timers(self.transient_dir, platform="linux")
        self.assertEqual(linux_res["status"], "warn")
        self.assertEqual(linux_res["timers"], ["ephemeral-job.timer", "temp-watch.timer"])

        darwin_res = AUTH_HEALTH.check_transient_timers(self.transient_dir, platform="darwin")
        self.assertEqual(darwin_res["status"], "skipped")
        self.assertEqual(darwin_res["timers"], [])

        with mock.patch.dict(os.environ, {"PATH": str(self.bin_dir)}):
            report = AUTH_HEALTH.collect_report(
                agent_dir=self.agent_dir,
                transient_dir=self.transient_dir,
                platform="linux",
                cli_timeout=0.5,
            )
        self.assertEqual(report["checks"]["transient_timers"]["status"], "warn")
        self.assertFalse(report["ok"])
        self.assertTrue(report["strict_ok"])

    def test_transient_timers_cli_flag_matches_host_platform(self) -> None:
        (self.transient_dir / "canary.timer").write_text("[Timer]\n", encoding="utf-8")
        result = self.run_cli("--strict", "--json", "--transient-dir", str(self.transient_dir))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        payload = json.loads(result.stdout)
        transient = payload["checks"]["transient_timers"]
        if sys.platform.startswith("linux"):
            self.assertEqual(transient["status"], "warn")
            self.assertEqual(transient["timers"], ["canary.timer"])
            self.assertTrue(payload["strict_ok"])
        else:
            self.assertEqual(transient["status"], "skipped")
            self.assertEqual(transient["timers"], [])

    def test_dot_wrapper_dispatches_auth_check_and_lists_in_help(self) -> None:
        help_run = subprocess.run([str(DOT), "help"], capture_output=True, text=True)
        self.assertEqual(help_run.returncode, 0, help_run.stderr)
        self.assertIn("auth-check", help_run.stdout)

        now = time.time()
        (self.agent_dir / "auth.json").write_text(
            json.dumps({"provider-ok": {"expires": int((now + 7200) * 1000)}}),
            encoding="utf-8",
        )
        make_executable(self.bin_dir / "gh", "#!/bin/sh\necho 'Logged in to github.com account octocat'\nexit 0\n")
        make_executable(self.bin_dir / "vercel", "#!/bin/sh\necho 'demo-user'\nexit 0\n")
        env = self.base_env(include_system_path=True)
        run = subprocess.run(
            [str(DOT), "auth-check", "--strict", "--json"],
            capture_output=True,
            text=True,
            env=env,
        )
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
        payload = json.loads(run.stdout)
        self.assertEqual(payload["checks"]["pi_auth"]["status"], "ok")
        self.assertEqual(payload["checks"]["cli"]["gh"], {"status": "authenticated", "account": "octocat"})
        self.assertEqual(payload["checks"]["cli"]["vercel"], {"status": "authenticated", "account": "demo-user"})


if __name__ == "__main__":
    unittest.main()
