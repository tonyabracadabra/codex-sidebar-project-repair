from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]


class CliE2ETests(unittest.TestCase):
    def test_module_entrypoint_dry_run_and_apply(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            existing = root / "existing"
            recovered = root / "recovered"
            existing.mkdir()
            recovered.mkdir()
            self._write_state(root, existing)
            db_path = root / "state_1.sqlite"
            self._create_threads_db(
                db_path,
                [
                    ("thread-existing", str(existing), 0, 100),
                    ("thread-recovered", str(recovered), 0, 200),
                ],
            )

            dry_run = self._run_cli("-m", "codex_sidebar_project_repair", "--codex-home", str(root))
            self.assertEqual(dry_run.returncode, 0, dry_run.stderr)
            self.assertIn("mode:         DRY-RUN", dry_run.stdout)
            self.assertIn(str(recovered), dry_run.stdout)
            self.assertEqual(self._roots(root), [str(existing)])

            apply = self._run_cli(
                "-m",
                "codex_sidebar_project_repair",
                "--codex-home",
                str(root),
                "--apply",
                "--allow-running",
            )
            self.assertEqual(apply.returncode, 0, apply.stderr)
            self.assertIn("Updated", apply.stdout)
            self.assertIn("Mirrored", apply.stdout)
            self.assertEqual(self._roots(root), [str(existing), str(recovered)])
            self.assertTrue(list(root.glob(".codex-global-state.json.bak-*")))
            self.assertTrue((root / ".codex-global-state.json.bak").exists())

    def test_wrapper_entrypoint(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            existing = root / "existing"
            recovered = root / "recovered"
            existing.mkdir()
            recovered.mkdir()
            self._write_state(root, existing)
            self._create_threads_db(root / "state_1.sqlite", [("thread-recovered", str(recovered), 0, 200)])

            result = self._run_cli("fix_codex_sidebar_projects.py", "--codex-home", str(root))

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("mode:         DRY-RUN", result.stdout)
            self.assertIn(str(recovered), result.stdout)

    @staticmethod
    def _run_cli(*args: str) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(REPO_ROOT)
        return subprocess.run(
            [sys.executable, *args],
            cwd=REPO_ROOT,
            env=env,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )

    @staticmethod
    def _write_state(root: Path, existing: Path) -> None:
        (root / ".codex-global-state.json").write_text(
            json.dumps(
                {
                    "electron-saved-workspace-roots": [str(existing)],
                    "project-order": [str(existing)],
                    "active-workspace-roots": [str(existing)],
                    "projectless-thread-ids": [],
                }
            ),
            encoding="utf-8",
        )

    @staticmethod
    def _create_threads_db(db_path: Path, rows: list[tuple[str, str, int, int]]) -> None:
        conn = sqlite3.connect(db_path)
        try:
            conn.execute("CREATE TABLE threads (id TEXT, cwd TEXT, archived INTEGER, updated_at INTEGER)")
            conn.executemany("INSERT INTO threads VALUES (?, ?, ?, ?)", rows)
            conn.commit()
        finally:
            conn.close()

    @staticmethod
    def _roots(root: Path) -> list[str]:
        state = json.loads((root / ".codex-global-state.json").read_text(encoding="utf-8"))
        roots = state["electron-saved-workspace-roots"]
        assert isinstance(roots, list)
        return [str(item) for item in roots]


if __name__ == "__main__":
    unittest.main()
