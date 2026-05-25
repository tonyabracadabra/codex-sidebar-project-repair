from __future__ import annotations

import argparse
import sys
import unittest
from pathlib import Path

from codex_sidebar_project_repair.auto_fix import build_auto_fix_arguments


class AutoFixTests(unittest.TestCase):
    def test_shared_auto_fix_arguments_are_platform_neutral(self) -> None:
        args = argparse.Namespace(
            codex_home=str(Path.home() / ".codex"),
            state_db=None,
            order="existing-first",
            include_archived=False,
            include_projectless=False,
            include_home=False,
            include_config_projects=True,
            include_missing=False,
            limit=5,
        )

        argv = build_auto_fix_arguments(args, Path("repair.py"))

        self.assertEqual(argv[0], sys.executable)
        self.assertIn("--apply", argv)
        self.assertIn("--skip-if-running", argv)
        self.assertIn("--quiet", argv)
        self.assertIn("--include-config-projects", argv)
        self.assertEqual(argv[-2:], ["--limit", "5"])


if __name__ == "__main__":
    unittest.main()
