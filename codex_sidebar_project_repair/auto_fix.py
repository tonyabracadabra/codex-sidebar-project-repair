"""Platform dispatch for self-healing installation."""

from __future__ import annotations

import shutil
import sys
from pathlib import Path
from typing import Protocol


class AutoFixArgs(Protocol):
    codex_home: str
    state_db: str | None
    order: str
    include_archived: bool
    include_projectless: bool
    include_home: bool
    include_config_projects: bool
    include_missing: bool
    limit: int
    auto_fix_interval: int


def install_repair_script(args: AutoFixArgs) -> Path:
    codex_home = Path(args.codex_home).expanduser()
    install_dir = codex_home / "scripts" / "codex-sidebar-project-repair"
    installed_package = install_dir / "codex_sidebar_project_repair"
    installed_script = install_dir / "fix_codex_sidebar_projects.py"
    install_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(
        Path(__file__).resolve().parent,
        installed_package,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    installed_script.write_text(
        "#!/usr/bin/env python3\n"
        '"""Installed wrapper for Codex sidebar project repair."""\n\n'
        "from codex_sidebar_project_repair.cli import main\n\n"
        'if __name__ == "__main__":\n'
        "    raise SystemExit(main())\n",
        encoding="utf-8",
    )
    if sys.platform != "win32":
        installed_script.chmod(0o755)
    return installed_script


def build_auto_fix_arguments(args: AutoFixArgs, script_path: Path) -> list[str]:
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
    if args.include_home:
        argv.append("--include-home")
    if args.include_config_projects:
        argv.append("--include-config-projects")
    if args.include_missing:
        argv.append("--include-missing")
    if args.limit > 0:
        argv.extend(["--limit", str(args.limit)])
    return argv


def install_auto_fix(args: AutoFixArgs) -> int:
    platform_name = str(sys.platform)
    if platform_name == "darwin":
        from .macos_auto_fix import install

        return install(args)
    if platform_name == "win32":
        from .windows_auto_fix import install

        return install(args)

    print("Self-healing installation is currently supported on macOS and Windows only.")
    print("You can still run dry-run/apply manually on this platform.")
    return 1


def uninstall_auto_fix() -> int:
    platform_name = str(sys.platform)
    if platform_name == "darwin":
        from .macos_auto_fix import uninstall

        return uninstall()
    if platform_name == "win32":
        from .windows_auto_fix import uninstall

        return uninstall()

    print("Self-healing uninstallation is currently supported on macOS and Windows only.")
    return 1
