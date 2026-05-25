from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from codex_sidebar_project_repair.core import RepairOptions, apply_repair_plan, build_repair_plan


class RepairCoreTests(unittest.TestCase):
    def test_plan_skips_noisy_paths_and_apply_creates_backup(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            project_a = root / "project-a"
            project_b = root / "project-b"
            project_a.mkdir()
            project_b.mkdir()
            state_path = root / ".codex-global-state.json"
            state_path.write_text(
                json.dumps(
                    {
                        "electron-saved-workspace-roots": [str(project_a)],
                        "project-order": [str(project_a)],
                        "active-workspace-roots": [str(project_a)],
                        "projectless-thread-ids": ["thread-projectless"],
                    }
                ),
                encoding="utf-8",
            )
            db_path = root / "state_1.sqlite"
            self._create_threads_db(
                db_path,
                [
                    ("thread-a", str(project_a), 0, 100),
                    ("thread-b", str(project_b), 0, 200),
                    ("thread-projectless", str(root), 0, 300),
                    ("thread-missing", str(root / "missing"), 0, 400),
                ],
            )

            plan = build_repair_plan(RepairOptions(codex_home=root, state_db=db_path))

            self.assertEqual(plan.added_roots, [str(project_b)])
            self.assertEqual(len(plan.skipped_projectless), 1)
            self.assertEqual(len(plan.skipped_missing), 1)
            backup_path = apply_repair_plan(plan)
            self.assertIsNotNone(backup_path)
            self.assertTrue(backup_path and backup_path.exists())
            updated = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(updated["electron-saved-workspace-roots"], [str(project_a), str(project_b)])
            self.assertEqual(updated["thread-workspace-root-hints"]["thread-b"], str(project_b))
            shadow = json.loads((root / ".codex-global-state.json.bak").read_text(encoding="utf-8"))
            self.assertEqual(shadow, updated)

    def test_recent_first_order(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            old_project = root / "old"
            new_project = root / "new"
            old_project.mkdir()
            new_project.mkdir()
            (root / ".codex-global-state.json").write_text(
                json.dumps(
                    {
                        "electron-saved-workspace-roots": [str(old_project)],
                        "project-order": [str(old_project)],
                    }
                ),
                encoding="utf-8",
            )
            db_path = root / "state_1.sqlite"
            self._create_threads_db(db_path, [("thread-new", str(new_project), 0, 900)])

            plan = build_repair_plan(RepairOptions(codex_home=root, state_db=db_path, order="recent-first"))

            self.assertEqual(plan.new_roots, [str(new_project), str(old_project)])
            self.assertEqual(plan.new_order, [str(new_project), str(old_project)])
            self.assertTrue(plan.roots_changed)
            self.assertTrue(plan.order_changed)

    def test_recent_first_can_reorder_without_adding_roots(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            old_project = root / "old"
            new_project = root / "new"
            old_project.mkdir()
            new_project.mkdir()
            state_path = root / ".codex-global-state.json"
            state_path.write_text(
                json.dumps(
                    {
                        "electron-saved-workspace-roots": [str(old_project), str(new_project)],
                        "project-order": [str(old_project), str(new_project)],
                    }
                ),
                encoding="utf-8",
            )
            db_path = root / "state_1.sqlite"
            self._create_threads_db(
                db_path,
                [("thread-old", str(old_project), 0, 100), ("thread-new", str(new_project), 0, 900)],
            )

            plan = build_repair_plan(RepairOptions(codex_home=root, state_db=db_path, order="recent-first"))

            self.assertEqual(plan.added_roots, [])
            self.assertEqual(plan.new_roots, [str(new_project), str(old_project)])
            self.assertTrue(plan.has_changes)
            apply_repair_plan(plan)
            updated = json.loads(state_path.read_text(encoding="utf-8"))
            self.assertEqual(updated["electron-saved-workspace-roots"], [str(new_project), str(old_project)])

    def test_nested_root_hints_choose_most_specific_root(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            parent = root / "repo"
            child = parent / "apps" / "ops"
            child.mkdir(parents=True)
            (root / ".codex-global-state.json").write_text(
                json.dumps(
                    {
                        "electron-saved-workspace-roots": [str(parent), str(child)],
                        "project-order": [str(parent), str(child)],
                    }
                ),
                encoding="utf-8",
            )
            db_path = root / "state_1.sqlite"
            self._create_threads_db(db_path, [("thread-child", str(child), 0, 900)])

            plan = build_repair_plan(RepairOptions(codex_home=root, state_db=db_path))

            self.assertEqual(plan.new_thread_workspace_root_hints["thread-child"], str(child))

    def test_config_projects_can_be_included(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            config_project = root / "from-config"
            config_project.mkdir()
            (root / ".codex-global-state.json").write_text("{}", encoding="utf-8")
            (root / "config.toml").write_text(f'[projects."{config_project}"]\ntrust_level = "trusted"\n', encoding="utf-8")
            db_path = root / "state_1.sqlite"
            self._create_threads_db(db_path, [])

            plan = build_repair_plan(
                RepairOptions(codex_home=root, state_db=db_path, include_config_projects=True)
            )

            self.assertEqual(plan.added_roots, [str(config_project)])

    @staticmethod
    def _create_threads_db(db_path: Path, rows: list[tuple[str, str, int, int]]) -> None:
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("CREATE TABLE threads (id TEXT, cwd TEXT, archived INTEGER, updated_at INTEGER)")
            conn.executemany("INSERT INTO threads VALUES (?, ?, ?, ?)", rows)
            conn.commit()
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
