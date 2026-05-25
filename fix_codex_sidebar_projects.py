#!/usr/bin/env python3
"""
Repair Codex Desktop's local Projects sidebar index.

The Codex thread database can still contain historical local projects even when
the Electron sidebar state only remembers a subset. This script rebuilds the
saved workspace-root list from local thread metadata, with a dry-run by default.
"""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any


WORKSPACE_ROOTS_KEY = "electron-saved-workspace-roots"
PROJECT_ORDER_KEY = "project-order"
ACTIVE_ROOTS_KEY = "active-workspace-roots"
PROJECTLESS_THREAD_IDS_KEY = "projectless-thread-ids"
LAUNCH_AGENT_LABEL = "com.local.codex-sidebar-project-repair"
VERSION = "0.1.0"


@dataclass(frozen=True)
class Candidate:
    path: str
    total_threads: int
    active_threads: int
    last_updated: int
    source: str


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Restore Codex Desktop sidebar Projects from local thread history.",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--version",
        action="version",
        version=f"%(prog)s {VERSION}",
    )
    parser.add_argument(
        "--codex-home",
        default=os.environ.get("CODEX_HOME", str(Path.home() / ".codex")),
        help="Codex home directory.",
    )
    parser.add_argument(
        "--state-db",
        default=None,
        help="Path to a specific state_*.sqlite database. Auto-detected when omitted.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write changes. Without this flag the script only prints a dry-run.",
    )
    parser.add_argument(
        "--include-archived",
        action="store_true",
        help="Include cwd values that only appear in archived threads.",
    )
    parser.add_argument(
        "--include-projectless",
        action="store_true",
        help="Include Codex projectless/generated thread directories.",
    )
    parser.add_argument(
        "--include-config-projects",
        action="store_true",
        help="Also include paths declared under [projects.*] in config.toml.",
    )
    parser.add_argument(
        "--include-missing",
        action="store_true",
        help="Keep paths even if they do not currently exist on disk.",
    )
    parser.add_argument(
        "--order",
        choices=("existing-first", "recent-first"),
        default="existing-first",
        help="How to merge newly discovered projects with existing sidebar order.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Maximum number of discovered thread cwd paths to add. 0 means no limit.",
    )
    parser.add_argument(
        "--allow-running",
        action="store_true",
        help="Allow --apply while Codex appears to be running. Normally this is blocked.",
    )
    parser.add_argument(
        "--skip-if-running",
        action="store_true",
        help="Exit successfully instead of failing when Codex is running. Useful for LaunchAgent mode.",
    )
    parser.add_argument(
        "--quiet",
        action="store_true",
        help="Only print errors or apply results.",
    )
    parser.add_argument(
        "--install-launch-agent",
        "--install-auto-fix",
        dest="install_launch_agent",
        action="store_true",
        help="Install a macOS LaunchAgent that periodically runs this script safely.",
    )
    parser.add_argument(
        "--uninstall-launch-agent",
        "--uninstall-auto-fix",
        dest="uninstall_launch_agent",
        action="store_true",
        help="Uninstall the macOS LaunchAgent created by --install-launch-agent.",
    )
    parser.add_argument(
        "--launch-agent-interval",
        type=int,
        default=900,
        help="LaunchAgent interval in seconds.",
    )
    return parser.parse_args()


def load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text())
    except FileNotFoundError:
        raise SystemExit(f"Missing Codex global state file: {path}")
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise SystemExit(f"Expected a JSON object in {path}")
    return value


def normalize_path(path: str) -> str:
    return os.path.abspath(os.path.expanduser(path))


def string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and item.strip()]


def dedupe(items: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        result.append(item)
    return result


def find_state_db(codex_home: Path, explicit: str | None) -> Path:
    if explicit:
        path = Path(explicit).expanduser()
        if not path.exists():
            raise SystemExit(f"State DB does not exist: {path}")
        return path

    candidates = sorted(codex_home.glob("state_*.sqlite"))
    usable: list[tuple[int, float, Path]] = []
    for path in candidates:
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            try:
                has_threads = conn.execute(
                    "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'threads'"
                ).fetchone()
                if not has_threads:
                    continue
                max_updated = conn.execute("SELECT COALESCE(MAX(updated_at), 0) FROM threads").fetchone()[0]
                usable.append((int(max_updated or 0), path.stat().st_mtime, path))
            finally:
                conn.close()
        except sqlite3.Error:
            continue

    if not usable:
        raise SystemExit(f"No usable state_*.sqlite with a threads table found in {codex_home}")
    usable.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return usable[0][2]


def collect_thread_candidates(
    db_path: Path,
    projectless_thread_ids: set[str],
    include_archived: bool,
    include_projectless: bool,
    include_missing: bool,
    limit: int,
) -> tuple[list[Candidate], list[str], list[str]]:
    by_path: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "active": 0, "last": 0})
    skipped_projectless: set[str] = set()
    skipped_missing: set[str] = set()

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            """
            SELECT id, cwd, archived, updated_at
            FROM threads
            WHERE cwd IS NOT NULL AND cwd != ''
            """
        ).fetchall()
    finally:
        conn.close()

    for thread_id, cwd, archived, updated_at in rows:
        if not include_archived and archived:
            continue
        if not include_projectless and thread_id in projectless_thread_ids:
            skipped_projectless.add(str(cwd))
            continue

        path = normalize_path(str(cwd))
        if not include_missing and not os.path.isdir(path):
            skipped_missing.add(path)
            continue

        entry = by_path[path]
        entry["total"] += 1
        if not archived:
            entry["active"] += 1
        entry["last"] = max(entry["last"], int(updated_at or 0))

    candidates = [
        Candidate(
            path=path,
            total_threads=stats["total"],
            active_threads=stats["active"],
            last_updated=stats["last"],
            source="threads",
        )
        for path, stats in by_path.items()
    ]
    candidates.sort(key=lambda item: item.last_updated, reverse=True)
    if limit > 0:
        candidates = candidates[:limit]
    return candidates, sorted(skipped_projectless), sorted(skipped_missing)


def parse_config_projects(config_path: Path, include_missing: bool) -> list[Candidate]:
    if not config_path.exists():
        return []
    pattern = re.compile(r'^\[projects\."(.+)"\]\s*$')
    candidates: list[Candidate] = []
    for line in config_path.read_text(errors="ignore").splitlines():
        match = pattern.match(line.strip())
        if not match:
            continue
        path = normalize_path(match.group(1).replace(r"\"", '"'))
        if not include_missing and not os.path.isdir(path):
            continue
        candidates.append(
            Candidate(path=path, total_threads=0, active_threads=0, last_updated=0, source="config")
        )
    return candidates


def looks_like_codex_running() -> bool:
    try:
        result = subprocess.run(
            ["ps", "-ax", "-o", "command="],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return False
    if result.returncode != 0:
        return False
    markers = ("Codex.app/Contents/MacOS/Codex", "Codex.app/Contents/Resources/codex app-server")
    return any(marker in line for line in result.stdout.splitlines() for marker in markers)


def launch_agents_dir() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def launch_agent_path() -> Path:
    return launch_agents_dir() / f"{LAUNCH_AGENT_LABEL}.plist"


def launchctl_bootout(plist_path: Path) -> None:
    target = f"gui/{os.getuid()}/{LAUNCH_AGENT_LABEL}"
    subprocess.run(["launchctl", "bootout", target], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["launchctl", "unload", str(plist_path)], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def launchctl_bootstrap(plist_path: Path) -> bool:
    domain = f"gui/{os.getuid()}"
    result = subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)], check=False)
    if result.returncode == 0:
        subprocess.run(["launchctl", "enable", f"{domain}/{LAUNCH_AGENT_LABEL}"], check=False)
        return True
    result = subprocess.run(["launchctl", "load", "-w", str(plist_path)], check=False)
    return result.returncode == 0


def build_agent_arguments(args: argparse.Namespace, script_path: Path) -> list[str]:
    argv = [
        sys.executable,
        str(script_path),
        "--apply",
        "--skip-if-running",
        "--quiet",
        "--codex-home",
        str(Path(args.codex_home).expanduser()),
        "--order",
        args.order,
    ]
    if args.state_db:
        argv.extend(["--state-db", str(Path(args.state_db).expanduser())])
    if args.include_archived:
        argv.append("--include-archived")
    if args.include_projectless:
        argv.append("--include-projectless")
    if args.include_config_projects:
        argv.append("--include-config-projects")
    if args.include_missing:
        argv.append("--include-missing")
    if args.limit > 0:
        argv.extend(["--limit", str(args.limit)])
    return argv


def install_launch_agent(args: argparse.Namespace) -> int:
    if sys.platform != "darwin":
        print("LaunchAgent installation is only supported on macOS.")
        return 1

    codex_home = Path(args.codex_home).expanduser()
    installed_script = codex_home / "scripts" / "fix_codex_sidebar_projects.py"
    installed_script.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(Path(__file__).resolve(), installed_script)
    installed_script.chmod(0o755)

    interval = max(60, int(args.launch_agent_interval))
    plist_path = launch_agent_path()
    log_dir = Path.home() / "Library" / "Logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    launch_agents_dir().mkdir(parents=True, exist_ok=True)

    plist = {
        "Label": LAUNCH_AGENT_LABEL,
        "ProgramArguments": build_agent_arguments(args, installed_script),
        "RunAtLoad": True,
        "StartInterval": interval,
        "WatchPaths": [str(codex_home / ".codex-global-state.json")],
        "StandardOutPath": str(log_dir / "codex-sidebar-project-repair.log"),
        "StandardErrorPath": str(log_dir / "codex-sidebar-project-repair.err.log"),
    }
    plist_path.write_bytes(plistlib.dumps(plist, sort_keys=True))
    launchctl_bootout(plist_path)
    loaded = launchctl_bootstrap(plist_path)
    print(f"Installed repair script: {installed_script}")
    print(f"Installed LaunchAgent: {plist_path}")
    print(f"Interval: {interval}s")
    print(f"Loaded now: {'yes' if loaded else 'no'}")
    if not loaded:
        print(f"Load manually with: launchctl load -w {plist_path}")
    return 0 if loaded else 1


def uninstall_launch_agent() -> int:
    if sys.platform != "darwin":
        print("LaunchAgent uninstallation is only supported on macOS.")
        return 1
    plist_path = launch_agent_path()
    launchctl_bootout(plist_path)
    if plist_path.exists():
        plist_path.unlink()
    print(f"Uninstalled LaunchAgent: {plist_path}")
    return 0


def merge_roots(existing: list[str], discovered: list[str], order: str) -> list[str]:
    if order == "recent-first":
        return dedupe(discovered + existing)
    return dedupe(existing + discovered)


def write_json_atomic(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(tmp_name, path)
    finally:
        try:
            os.unlink(tmp_name)
        except FileNotFoundError:
            pass


def fmt_ts(value: int) -> str:
    if value <= 0:
        return "-"
    return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M:%S")


def main() -> int:
    args = parse_args()
    if args.install_launch_agent:
        return install_launch_agent(args)
    if args.uninstall_launch_agent:
        return uninstall_launch_agent()

    codex_home = Path(args.codex_home).expanduser()
    global_state_path = codex_home / ".codex-global-state.json"
    config_path = codex_home / "config.toml"
    db_path = find_state_db(codex_home, args.state_db)

    state = load_json(global_state_path)
    projectless_thread_ids = set(string_list(state.get(PROJECTLESS_THREAD_IDS_KEY)))
    existing_roots = dedupe([normalize_path(path) for path in string_list(state.get(WORKSPACE_ROOTS_KEY))])
    existing_order = dedupe([normalize_path(path) for path in string_list(state.get(PROJECT_ORDER_KEY))])
    active_roots = dedupe([normalize_path(path) for path in string_list(state.get(ACTIVE_ROOTS_KEY))])

    thread_candidates, skipped_projectless, skipped_missing = collect_thread_candidates(
        db_path=db_path,
        projectless_thread_ids=projectless_thread_ids,
        include_archived=args.include_archived,
        include_projectless=args.include_projectless,
        include_missing=args.include_missing,
        limit=args.limit,
    )
    config_candidates = parse_config_projects(config_path, args.include_missing) if args.include_config_projects else []

    candidates_by_path: dict[str, Candidate] = {}
    for candidate in config_candidates + thread_candidates:
        previous = candidates_by_path.get(candidate.path)
        if previous is None or candidate.last_updated > previous.last_updated:
            candidates_by_path[candidate.path] = candidate

    discovered = [candidate.path for candidate in sorted(candidates_by_path.values(), key=lambda item: item.last_updated, reverse=True)]
    new_roots = merge_roots(existing_roots, discovered, args.order)
    new_order = merge_roots(existing_order or existing_roots, discovered, args.order)
    added_roots = [path for path in new_roots if path not in existing_roots]
    added_order = [path for path in new_order if path not in existing_order]

    if not args.quiet:
        print("Codex sidebar project repair")
        print(f"  codex_home:   {codex_home}")
        print(f"  global_state: {global_state_path}")
        print(f"  state_db:     {db_path}")
        print(f"  mode:         {'APPLY' if args.apply else 'DRY-RUN'}")
        print()
        print("Current state")
        print(f"  sidebar roots: {len(existing_roots)}")
        print(f"  project order: {len(existing_order)}")
        print(f"  active roots:  {len(active_roots)}")
        print()
        print("Discovered")
        print(f"  thread cwd candidates: {len(thread_candidates)}")
        print(f"  config project candidates: {len(config_candidates)}")
        print(f"  skipped projectless cwd: {len(skipped_projectless)}")
        print(f"  skipped missing cwd: {len(skipped_missing)}")
        print()

        if added_roots:
            print("Will add to sidebar roots")
            for path in added_roots:
                candidate = candidates_by_path.get(path)
                if candidate:
                    print(
                        f"  {path}  source={candidate.source} active={candidate.active_threads} "
                        f"total={candidate.total_threads} last={fmt_ts(candidate.last_updated)}"
                    )
                else:
                    print(f"  {path}")
        else:
            print("No missing sidebar roots found.")
        print()

        if added_order:
            print(f"Will add {len(added_order)} paths to project order.")
        else:
            print("No missing project-order paths found.")

    if not args.apply:
        if not args.quiet:
            print()
            print("Dry-run only. Re-run with --apply after quitting Codex Desktop to write changes.")
        return 0

    if looks_like_codex_running() and not args.allow_running:
        if args.skip_if_running:
            return 0
        print()
        print("Codex appears to be running. Quit Codex Desktop first, or pass --allow-running.")
        return 2

    if not added_roots and not added_order:
        if not args.quiet:
            print()
            print("Nothing to change.")
        return 0

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = global_state_path.with_name(f"{global_state_path.name}.bak-{timestamp}")
    shutil.copy2(global_state_path, backup_path)

    state[WORKSPACE_ROOTS_KEY] = new_roots
    state[PROJECT_ORDER_KEY] = new_order
    if active_roots:
        state[ACTIVE_ROOTS_KEY] = active_roots
    elif new_roots:
        state[ACTIVE_ROOTS_KEY] = [new_roots[0]]

    write_json_atomic(global_state_path, state)
    print()
    print(f"Updated {global_state_path}")
    print(f"Backup: {backup_path}")
    print("Reopen Codex Desktop to reload the sidebar.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
