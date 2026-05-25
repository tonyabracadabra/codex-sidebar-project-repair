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
THREAD_WORKSPACE_ROOT_HINTS_KEY = "thread-workspace-root-hints"
GLOBAL_STATE_SHADOW_SUFFIX = ".bak"


@dataclass(frozen=True)
class Candidate:
    path: str
    total_threads: int
    active_threads: int
    last_updated: int
    source: str


@dataclass(frozen=True)
class ThreadRecord:
    thread_id: str
    cwd: str
    archived: bool
    updated_at: int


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
    global_state_shadow_path: Path
    config_path: Path
    db_path: Path
    state: dict[str, Any]
    existing_roots: list[str]
    existing_order: list[str]
    active_roots: list[str]
    existing_thread_workspace_root_hints: dict[str, str]
    thread_records: list[ThreadRecord]
    thread_candidates: list[Candidate]
    config_candidates: list[Candidate]
    candidates_by_path: dict[str, Candidate]
    discovered: list[str]
    new_roots: list[str]
    new_order: list[str]
    new_active_roots: list[str]
    new_thread_workspace_root_hints: dict[str, str]
    added_roots: list[str]
    added_order: list[str]
    roots_changed: bool
    order_changed: bool
    added_thread_workspace_root_hints: dict[str, str]
    changed_thread_workspace_root_hints: dict[str, str]
    active_roots_changed: bool
    shadow_state_needs_update: bool
    skipped_projectless: list[str]
    skipped_home: list[str]
    skipped_missing: list[str]

    @property
    def hints_changed(self) -> bool:
        return bool(self.added_thread_workspace_root_hints or self.changed_thread_workspace_root_hints)

    @property
    def has_changes(self) -> bool:
        return bool(
            self.added_roots
            or self.added_order
            or self.roots_changed
            or self.order_changed
            or self.hints_changed
            or self.active_roots_changed
            or self.shadow_state_needs_update
        )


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


def load_json_if_exists(path: Path) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


def string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and item.strip()]


def string_dict(value: Any) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    result: dict[str, str] = {}
    for key, item in value.items():
        if isinstance(key, str) and isinstance(item, str) and key.strip() and item.strip():
            result[key] = normalize_path(item)
    return result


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
) -> tuple[list[Candidate], list[ThreadRecord], list[str], list[str], list[str]]:
    by_path: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "active": 0, "last": 0})
    records: list[ThreadRecord] = []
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

        normalized_thread_id = str(thread_id)
        normalized_updated_at = int(updated_at or 0)
        is_archived = bool(archived)
        records.append(
            ThreadRecord(
                thread_id=normalized_thread_id,
                cwd=path,
                archived=is_archived,
                updated_at=normalized_updated_at,
            )
        )

        entry = by_path[path]
        entry["total"] += 1
        if not is_archived:
            entry["active"] += 1
        entry["last"] = max(entry["last"], normalized_updated_at)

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
        limited_paths = {candidate.path for candidate in candidates[:limit]}
        candidates = candidates[:limit]
        records = [record for record in records if record.cwd in limited_paths]
    return candidates, records, sorted(skipped_projectless), sorted(skipped_home), sorted(skipped_missing)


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


def choose_workspace_root(cwd: str, roots: list[str]) -> str | None:
    normalized_cwd = normalize_path(cwd)
    matches = [root for root in roots if normalized_cwd == root or normalized_cwd.startswith(root.rstrip(os.sep) + os.sep)]
    if not matches:
        return None
    return max(matches, key=len)


def build_thread_workspace_root_hints(
    existing_hints: dict[str, str],
    thread_records: list[ThreadRecord],
    roots: list[str],
) -> dict[str, str]:
    hints = dict(existing_hints)
    for record in thread_records:
        root = choose_workspace_root(record.cwd, roots)
        if root is not None:
            hints[record.thread_id] = root
    return hints


def build_updated_state(plan: RepairPlan) -> dict[str, Any]:
    updated = dict(plan.state)
    updated[WORKSPACE_ROOTS_KEY] = plan.new_roots
    updated[PROJECT_ORDER_KEY] = plan.new_order
    if plan.new_active_roots:
        updated[ACTIVE_ROOTS_KEY] = plan.new_active_roots
    else:
        updated.pop(ACTIVE_ROOTS_KEY, None)
    if plan.new_thread_workspace_root_hints:
        updated[THREAD_WORKSPACE_ROOT_HINTS_KEY] = plan.new_thread_workspace_root_hints
    else:
        updated.pop(THREAD_WORKSPACE_ROOT_HINTS_KEY, None)
    return updated


def build_repair_plan(options: RepairOptions) -> RepairPlan:
    codex_home = options.codex_home.expanduser()
    global_state_path = codex_home / ".codex-global-state.json"
    global_state_shadow_path = global_state_path.with_name(f"{global_state_path.name}{GLOBAL_STATE_SHADOW_SUFFIX}")
    config_path = codex_home / "config.toml"
    db_path = find_state_db(codex_home, options.state_db)

    state = load_json(global_state_path)
    projectless_thread_ids = set(string_list(state.get(PROJECTLESS_THREAD_IDS_KEY)))
    existing_roots = dedupe([normalize_path(path) for path in string_list(state.get(WORKSPACE_ROOTS_KEY))])
    existing_order = dedupe([normalize_path(path) for path in string_list(state.get(PROJECT_ORDER_KEY))])
    active_roots = dedupe([normalize_path(path) for path in string_list(state.get(ACTIVE_ROOTS_KEY))])
    existing_hints = string_dict(state.get(THREAD_WORKSPACE_ROOT_HINTS_KEY))

    thread_candidates, thread_records, skipped_projectless, skipped_home, skipped_missing = collect_thread_candidates(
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
    new_active_roots = [root for root in active_roots if root in new_roots]
    if not new_active_roots and new_roots:
        new_active_roots = [new_roots[0]]
    new_hints = build_thread_workspace_root_hints(existing_hints, thread_records, new_roots)
    added_hints = {key: value for key, value in new_hints.items() if key not in existing_hints}
    changed_hints = {key: value for key, value in new_hints.items() if key in existing_hints and existing_hints[key] != value}

    plan = RepairPlan(
        codex_home=codex_home,
        global_state_path=global_state_path,
        global_state_shadow_path=global_state_shadow_path,
        config_path=config_path,
        db_path=db_path,
        state=state,
        existing_roots=existing_roots,
        existing_order=existing_order,
        active_roots=active_roots,
        existing_thread_workspace_root_hints=existing_hints,
        thread_records=thread_records,
        thread_candidates=thread_candidates,
        config_candidates=config_candidates,
        candidates_by_path=candidates_by_path,
        discovered=discovered,
        new_roots=new_roots,
        new_order=new_order,
        new_active_roots=new_active_roots,
        new_thread_workspace_root_hints=new_hints,
        added_roots=[path for path in new_roots if path not in existing_roots],
        added_order=[path for path in new_order if path not in existing_order],
        roots_changed=new_roots != existing_roots,
        order_changed=new_order != existing_order,
        added_thread_workspace_root_hints=added_hints,
        changed_thread_workspace_root_hints=changed_hints,
        active_roots_changed=new_active_roots != active_roots,
        shadow_state_needs_update=False,
        skipped_projectless=skipped_projectless,
        skipped_home=skipped_home,
        skipped_missing=skipped_missing,
    )
    shadow_state = load_json_if_exists(global_state_shadow_path)
    plan.shadow_state_needs_update = shadow_state != build_updated_state(plan)
    return plan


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
    if plan.global_state_shadow_path.exists():
        shadow_backup_path = plan.global_state_shadow_path.with_name(
            f"{plan.global_state_shadow_path.name}.bak-{timestamp}"
        )
        shadow_backup_path.write_bytes(plan.global_state_shadow_path.read_bytes())

    updated_state = build_updated_state(plan)
    write_json_atomic(plan.global_state_path, updated_state)
    write_json_atomic(plan.global_state_shadow_path, updated_state)
    return backup_path


def fmt_ts(value: int) -> str:
    if value <= 0:
        return "-"
    return datetime.fromtimestamp(value).strftime("%Y-%m-%d %H:%M:%S")
