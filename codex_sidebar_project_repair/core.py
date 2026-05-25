"""Shared Codex sidebar repair logic.

This module is intentionally platform-neutral. It knows how to read Codex's
local state, discover project folders from local thread history, and produce a
repair plan. It does not install background tasks or inspect OS processes.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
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


@dataclass(frozen=True)
class Candidate:
    path: str
    total_threads: int
    active_threads: int
    last_updated: int
    source: str


@dataclass(frozen=True)
class RepairOptions:
    codex_home: Path
    state_db: Path | None = None
    include_archived: bool = False
    include_projectless: bool = False
    include_home: bool = False
    include_config_projects: bool = False
    include_missing: bool = False
    order: str = "existing-first"
    limit: int = 0


@dataclass
class RepairPlan:
    codex_home: Path
    global_state_path: Path
    config_path: Path
    db_path: Path
    state: dict[str, Any]
    existing_roots: list[str]
    existing_order: list[str]
    active_roots: list[str]
    thread_candidates: list[Candidate]
    config_candidates: list[Candidate]
    candidates_by_path: dict[str, Candidate]
    discovered: list[str]
    new_roots: list[str]
    new_order: list[str]
    added_roots: list[str]
    added_order: list[str]
    skipped_projectless: list[str]
    skipped_home: list[str]
    skipped_missing: list[str]

    @property
    def has_changes(self) -> bool:
        return bool(self.added_roots or self.added_order)


def normalize_path(path: str) -> str:
    return os.path.abspath(os.path.expanduser(path))


def sqlite_readonly_uri(path: Path) -> str:
    """Build a SQLite read-only URI that works with POSIX and Windows paths."""
    return path.expanduser().resolve().as_uri() + "?mode=ro"


def load_json(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise SystemExit(f"Missing Codex global state file: {path}")
    except json.JSONDecodeError as exc:
        raise SystemExit(f"Invalid JSON in {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise SystemExit(f"Expected a JSON object in {path}")
    return value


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


def find_state_db(codex_home: Path, explicit: Path | None = None) -> Path:
    if explicit:
        path = explicit.expanduser()
        if not path.exists():
            raise SystemExit(f"State DB does not exist: {path}")
        return path

    candidates = sorted(codex_home.glob("state_*.sqlite"))
    usable: list[tuple[int, float, Path]] = []
    for path in candidates:
        try:
            conn = sqlite3.connect(sqlite_readonly_uri(path), uri=True)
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
    *,
    include_archived: bool,
    include_projectless: bool,
    include_home: bool,
    include_missing: bool,
    limit: int,
) -> tuple[list[Candidate], list[str], list[str], list[str]]:
    by_path: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "active": 0, "last": 0})
    skipped_projectless: set[str] = set()
    skipped_home: set[str] = set()
    skipped_missing: set[str] = set()
    home_path = normalize_path(str(Path.home()))

    conn = sqlite3.connect(sqlite_readonly_uri(db_path), uri=True)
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
        if not include_home and path == home_path:
            skipped_home.add(path)
            continue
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
    return candidates, sorted(skipped_projectless), sorted(skipped_home), sorted(skipped_missing)


def parse_config_projects(config_path: Path, include_missing: bool) -> list[Candidate]:
    if not config_path.exists():
        return []

    paths: list[str] = []
    pattern = re.compile(r'^\[projects\."(.+)"\]\s*$')
    for line in config_path.read_text(errors="ignore").splitlines():
        match = pattern.match(line.strip())
        if match:
            paths.append(match.group(1).replace(r"\"", '"').replace(r"\\", "\\"))

    candidates: list[Candidate] = []
    seen: set[str] = set()
    for raw_path in paths:
        if raw_path in seen:
            continue
        seen.add(raw_path)
        path = normalize_path(raw_path)
        if not include_missing and not os.path.isdir(path):
            continue
        candidates.append(Candidate(path=path, total_threads=0, active_threads=0, last_updated=0, source="config"))
    return candidates


def merge_roots(existing: list[str], discovered: list[str], order: str) -> list[str]:
    if order == "recent-first":
        return dedupe(discovered + existing)
    return dedupe(existing + discovered)


def build_repair_plan(options: RepairOptions) -> RepairPlan:
    codex_home = options.codex_home.expanduser()
    global_state_path = codex_home / ".codex-global-state.json"
    config_path = codex_home / "config.toml"
    db_path = find_state_db(codex_home, options.state_db)

    state = load_json(global_state_path)
    projectless_thread_ids = set(string_list(state.get(PROJECTLESS_THREAD_IDS_KEY)))
    existing_roots = dedupe([normalize_path(path) for path in string_list(state.get(WORKSPACE_ROOTS_KEY))])
    existing_order = dedupe([normalize_path(path) for path in string_list(state.get(PROJECT_ORDER_KEY))])
    active_roots = dedupe([normalize_path(path) for path in string_list(state.get(ACTIVE_ROOTS_KEY))])

    thread_candidates, skipped_projectless, skipped_home, skipped_missing = collect_thread_candidates(
        db_path,
        projectless_thread_ids,
        include_archived=options.include_archived,
        include_projectless=options.include_projectless,
        include_home=options.include_home,
        include_missing=options.include_missing,
        limit=options.limit,
    )
    config_candidates = parse_config_projects(config_path, options.include_missing) if options.include_config_projects else []

    candidates_by_path: dict[str, Candidate] = {}
    for candidate in config_candidates + thread_candidates:
        previous = candidates_by_path.get(candidate.path)
        if previous is None or candidate.last_updated > previous.last_updated:
            candidates_by_path[candidate.path] = candidate

    discovered = [
        candidate.path
        for candidate in sorted(candidates_by_path.values(), key=lambda item: item.last_updated, reverse=True)
    ]
    new_roots = merge_roots(existing_roots, discovered, options.order)
    new_order = merge_roots(existing_order or existing_roots, discovered, options.order)

    return RepairPlan(
        codex_home=codex_home,
        global_state_path=global_state_path,
        config_path=config_path,
        db_path=db_path,
        state=state,
        existing_roots=existing_roots,
        existing_order=existing_order,
        active_roots=active_roots,
        thread_candidates=thread_candidates,
        config_candidates=config_candidates,
        candidates_by_path=candidates_by_path,
        discovered=discovered,
        new_roots=new_roots,
        new_order=new_order,
        added_roots=[path for path in new_roots if path not in existing_roots],
        added_order=[path for path in new_order if path not in existing_order],
        skipped_projectless=skipped_projectless,
        skipped_home=skipped_home,
        skipped_missing=skipped_missing,
    )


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


def apply_repair_plan(plan: RepairPlan) -> Path | None:
    if not plan.has_changes:
        return None

    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = plan.global_state_path.with_name(f"{plan.global_state_path.name}.bak-{timestamp}")
    backup_path.write_bytes(plan.global_state_path.read_bytes())

    plan.state[WORKSPACE_ROOTS_KEY] = plan.new_roots
    plan.state[PROJECT_ORDER_KEY] = plan.new_order
    if plan.active_roots:
        plan.state[ACTIVE_ROOTS_KEY] = plan.active_roots
    elif plan.new_roots:
        plan.state[ACTIVE_ROOTS_KEY] = [plan.new_roots[0]]

    write_json_atomic(plan.global_state_path, plan.state)
    return backup_path


def fmt_ts(value: int) -> str:
    if value <= 0:
        return "-"
    return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M:%S")
