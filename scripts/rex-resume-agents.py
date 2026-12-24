#!/usr/bin/env python3
"""Reopen every Pi conversation in its own Rex tab after a Rex server restart.

  rex-resume-agents snapshot            record each tab's conversation and startup options
  rex-resume-agents resume [--dry-run]  type each resume command into its restored, empty shell
  rex-resume-agents check               compare the open tabs with the last snapshot

Rex turns its own program resume off when the server runs as root. This fills that
gap. It types only into a shell that started after the snapshot, has no child
process and is not showing a full-screen program. Everything else is reported.

Optional config, ~/.config/rex-resume-agents.json, adds flags by tab label:
  {"label_flags": {"PM": ["-e", "/path/to/extension.ts"]}}
"""
import argparse
import datetime
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

HOME = Path.home()
PANES = HOME / ".local/state/rex-safe-upgrade/panes"
STATE = Path(os.environ.get("REX_RESUME_AGENTS_STATE") or HOME / ".local/state/rex-resume-agents")
CONFIG = Path(os.environ.get("REX_RESUME_AGENTS_CONFIG") or HOME / ".config/rex-resume-agents.json")
KEPT_ENV = ("PI_MODEL_FALLBACK_EXCLUDE",)
SHELLS = {"bash", "zsh", "sh", "dash", "fish"}
CLOCK_TICKS = os.sysconf("SC_CLK_TCK")


def rex(*args):
    result = subprocess.run(["rex", "--autostart=false", *args], capture_output=True, text=True, timeout=20)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"rex {args[0]} failed")
    return result.stdout


def rex_json(*args):
    return json.loads(rex(*args))


def proc_stat(pid):
    try:
        fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    except (OSError, IndexError):
        return None
    return {"ppid": int(fields[1]), "start_ticks": fields[19]}


def started_at(pid):
    stat = proc_stat(pid)
    if stat is None:
        return None
    boot = next(int(line.split()[1]) for line in Path("/proc/stat").read_text().splitlines() if line.startswith("btime "))
    return boot + int(stat["start_ticks"]) / CLOCK_TICKS


def has_children(pid):
    return any((stat := proc_stat(entry)) and stat["ppid"] == pid for entry in os.listdir("/proc") if entry.isdigit())


def pane_record(block):
    try:
        return json.loads((PANES / f"{block.removeprefix('block:')}.json").read_text())
    except (OSError, ValueError):
        return None


def live_pi(block):
    record = pane_record(block)
    if not record or record.get("kind") != "pi" or record.get("block") != block:
        return None
    stat = proc_stat(record["pid"])
    return record if stat and stat["start_ticks"] == str(record["startTicks"]) else None


def process_env(pid):
    pairs = (item.split("=", 1) for item in Path(f"/proc/{pid}/environ").read_text(errors="replace").split("\0") if "=" in item)
    return dict(pairs)


def tabs():
    listing = rex_json("ls", "--json")
    for session in listing if isinstance(listing, list) else listing["sessions"]:
        detail = rex_json("session", "inspect", session.get("session_id") or session["id"], "--json")
        for window in detail["windows"]:
            for layer in window["layers"]:
                for block in layer["blocks"]:
                    yield {"session_id": detail.get("session_id") or session.get("session_id") or session["id"],
                           "session": detail.get("label") or session.get("label"), "tab": window.get("label"),
                           "block": block["block_id"]}


def label_flags():
    try:
        return json.loads(CONFIG.read_text()).get("label_flags", {})
    except FileNotFoundError:
        return {}


def project_extensions(cwd):
    try:
        return json.loads((Path(cwd) / ".pi/settings.json").read_text()).get("extensions", [])
    except (OSError, ValueError):
        return []


def resume_command(entry):
    env = dict(entry["env"])
    if entry["agent_dir"]:
        env["PI_CODING_AGENT_DIR"] = entry["agent_dir"]
    words = [f"{name}={shlex.quote(value)}" for name, value in sorted(env.items())]
    words += ["pi", *map(shlex.quote, entry["flags"])]
    if entry["has_messages"]:
        words += ["--session", shlex.quote(entry["session_file"])]
    return f"cd -- {shlex.quote(entry['cwd'])} && {' '.join(words)}"


def snapshot():
    flags_by_label, agents, other = label_flags(), [], []
    for tab in tabs():
        record = live_pi(tab["block"])
        if record is None:
            other.append(tab)
            continue
        if record["hasMessages"] and not Path(record["sessionFile"]).is_file():
            raise RuntimeError(f"{tab['session']} / {tab['tab']}: conversation file is missing")
        env = process_env(record["pid"])
        flags = list(flags_by_label.get(tab["tab"], []))
        if flags[:1] == ["-e"] and flags[1] in project_extensions(record["cwd"]):
            flags = []
        agents.append({**tab, "cwd": record["cwd"], "agent_dir": record["agentDir"], "session_file": record["sessionFile"],
                       "conversation": record["sessionId"], "has_messages": record["hasMessages"], "flags": flags,
                       "env": {name: env[name] for name in KEPT_ENV if env.get(name)}})
    seen = [agent["session_file"] for agent in agents if agent["has_messages"]]
    if len(seen) != len(set(seen)):
        raise RuntimeError("two tabs have the same conversation open")
    data = {"taken_at": time.time(), "agents": agents, "other_tabs": other}
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    for name in (f"snapshot-{stamp}.json", "latest.json"):
        temporary = STATE / f"{name}.tmp"
        temporary.write_text(json.dumps(data, indent=1))
        temporary.chmod(0o600)
        temporary.replace(STATE / name)
    print(f"recorded {len(agents)} Pi tabs, {len(other)} other tabs: {STATE / 'latest.json'}")
    return 0


def why_not_empty(entry, taken_at):
    target = ("-s", entry["session_id"], "-b", entry["block"])
    process = rex_json("block", "call", *target, "process")
    child, foreground = process.get("child"), process.get("foreground")
    if not child or not foreground or child["pid"] != foreground["pid"]:
        return "a program is running"
    if child["name"] not in SHELLS:
        return f"not a shell: {child['name']}"
    if (started_at(child["pid"]) or 0) <= taken_at:
        return "the shell is older than the snapshot"
    if has_children(child["pid"]):
        return "the shell has a child process"
    if rex_json("block", "call", *target, "modes")["screen"] == "alternate":
        return "a full-screen program is showing"
    return None


def wait_until_empty(entry, taken_at, seconds=20):
    deadline = time.time() + seconds
    while True:
        reason = why_not_empty(entry, taken_at)
        if reason is None:
            time.sleep(1)
            reason = why_not_empty(entry, taken_at)
        if reason is None or time.time() > deadline:
            return reason
        time.sleep(1)


def is_open(entry):
    record = live_pi(entry["block"])
    if record is None or (entry["has_messages"] and record["sessionId"] != entry["conversation"]):
        return False
    env = process_env(record["pid"])
    return record["cwd"] == entry["cwd"] and all(env.get(name) == value for name, value in entry["env"].items())


def load_snapshot():
    return json.loads((STATE / "latest.json").read_text())


def report(results):
    for entry, outcome in results:
        print(f"{outcome:44} {entry['session']} / {entry['tab']}")
        if not outcome.startswith(("open", "would")):
            print(f"    run in that tab: {resume_command(entry)}")
    good = sum(outcome.startswith(("open", "would")) for _, outcome in results)
    print(f"{good} of {len(results)} Pi tabs ok")
    return 0 if good == len(results) else 1


def resume(dry_run):
    data = load_snapshot()
    present = {tab["block"] for tab in tabs()}
    results, typed = [], []
    for entry in data["agents"]:
        if entry["block"] not in present:
            results.append((entry, "tab no longer exists"))
        elif live_pi(entry["block"]):
            results.append((entry, "open already" if is_open(entry) else "a different Pi is open here"))
        elif reason := wait_until_empty(entry, data["taken_at"]):
            results.append((entry, f"left alone: {reason}"))
        elif dry_run:
            results.append((entry, "would resume"))
        else:
            rex("send", "--submit", "-s", entry["session_id"], "-b", entry["block"], resume_command(entry))
            typed.append(entry)
            time.sleep(1.5)
    deadline = time.time() + 90
    waiting = list(typed)
    while waiting and time.time() < deadline:
        waiting = [entry for entry in waiting if not is_open(entry)]
        time.sleep(1)
    results += [(entry, "did not reopen in 90 s" if entry in waiting else "open, resumed") for entry in typed]
    return report(results)


def check():
    return report([(entry, "open" if is_open(entry) else "not open as recorded") for entry in load_snapshot()["agents"]])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", choices=("snapshot", "resume", "check"))
    parser.add_argument("--dry-run", action="store_true", help="with resume: type nothing")
    args = parser.parse_args(argv)
    try:
        if args.command == "snapshot":
            return snapshot()
        return resume(args.dry_run) if args.command == "resume" else check()
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"rex-resume-agents: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
