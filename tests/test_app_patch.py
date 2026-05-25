from __future__ import annotations

import json
import struct
import tempfile
import unittest
from pathlib import Path

from codex_sidebar_project_repair.app_patch import (
    HELPER_INSERT_NEEDLE,
    PATCH_MARKER,
    STATE_CONSTRUCTOR_NEEDLE,
    _upgrade_patched_main_source,
    install_app_patch,
    uninstall_app_patch,
)
from codex_sidebar_project_repair.asar_archive import read_header, read_packed_file


class AppPatchTests(unittest.TestCase):
    def test_install_and_uninstall_app_patch_on_fake_asar(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            asar_path = root / "app.asar"
            codex_home = root / "codex-home"
            main_file = ".vite/build/main-test.js"
            source = f"const i=1;function gr(e){{return e}}{HELPER_INSERT_NEEDLE}{STATE_CONSTRUCTOR_NEEDLE}0;"
            self._write_fake_asar(asar_path, main_file, source.encode("utf-8"))

            result = install_app_patch(asar_path, codex_home)

            self.assertFalse(result.already_patched)
            self.assertTrue(result.backup_path and result.backup_path.exists())
            patched = self._read_main(asar_path, main_file)
            self.assertIn(PATCH_MARKER, patched)
            self.assertIn("__codexSidebarProjectRepair(this.filePath,br(this.filePath))", patched)

            restore = uninstall_app_patch(asar_path, codex_home)

            self.assertTrue(restore.was_patched)
            self.assertEqual(self._read_main(asar_path, main_file), source)

    def test_upgrade_existing_patch_switches_to_recent_first_helper(self) -> None:
        old_source = (
            "function __codexSidebarProjectRepair(statePath,state){return state}\n"
            f"{HELPER_INSERT_NEEDLE}constructor(){{}}"
        )

        upgraded = _upgrade_patched_main_source(old_source)

        self.assertIn("roots=dedupe([...discovered,...oldRoots])", upgraded)
        self.assertNotIn("function __codexSidebarProjectRepair(statePath,state){return state}", upgraded)

    @staticmethod
    def _read_main(asar_path: Path, main_file: str) -> str:
        parsed = read_header(asar_path)
        return read_packed_file(asar_path, parsed, main_file).decode("utf-8")

    @staticmethod
    def _write_fake_asar(path: Path, file_path: str, data: bytes) -> None:
        parts = file_path.split("/")
        leaf: dict[str, object] = {"size": len(data), "offset": "0"}
        node = leaf
        for part in reversed(parts[1:]):
            node = {"files": {part: node}}
        header = {"files": {parts[0]: node}}
        raw_header = json.dumps(header, separators=(",", ":")).encode("utf-8")
        padding = b"\0" * ((4 - len(raw_header) % 4) % 4)
        padded = len(raw_header) + len(padding)
        with path.open("wb") as handle:
            handle.write(struct.pack("<IIII", 4, 8 + padded, 4 + padded, len(raw_header)))
            handle.write(raw_header)
            handle.write(padding)
            handle.write(data)


if __name__ == "__main__":
    unittest.main()
