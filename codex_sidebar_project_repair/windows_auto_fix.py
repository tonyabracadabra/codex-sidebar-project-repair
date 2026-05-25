"""Windows Task Scheduler self-healing installer.

Implemented for Windows, but this project currently verifies releases on macOS.
Please run a dry-run before enabling scheduled repair and report Windows issues.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Protocol

from .auto_fix import build_auto_fix_arguments, install_repair_script

PERIODIC_TASK_NAME = "Codex Sidebar Project Repair"
LOGON_TASK_NAME = "Codex Sidebar Project Repair Logon"


class WindowsAutoFixArgs(Protocol):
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


def install(args: WindowsAutoFixArgs) -> int:
    installed_script = install_repair_script(args)
    command = subprocess.list2cmdline(build_auto_fix_arguments(args, installed_script))
    minutes = max(1, int(args.auto_fix_interval) // 60)

    periodic = _run_schtasks(
        [
            "schtasks",
            "/Create",
            "/F",
            "/TN",
            PERIODIC_TASK_NAME,
            "/TR",
            command,
            "/SC",
            "MINUTE",
            "/MO",
            str(minutes),
        ]
    )
    logon = _run_schtasks(
        [
            "schtasks",
            "/Create",
            "/F",
            "/TN",
            LOGON_TASK_NAME,
            "/TR",
            command,
            "/SC",
            "ONLOGON",
        ]
    )

    print(f"Installed repair script: {installed_script}")
    print(f"Installed Windows scheduled task: {PERIODIC_TASK_NAME} every {minutes} minute(s)")
    print(f"Installed Windows scheduled task: {LOGON_TASK_NAME} at logon")
    print("Windows support is implemented but not yet maintainer-verified. Run a dry-run first and report issues.")

    ok = periodic.returncode == 0 and logon.returncode == 0
    if not ok:
        _print_failure(periodic)
        _print_failure(logon)
    return 0 if ok else 1


def uninstall() -> int:
    for task_name in (PERIODIC_TASK_NAME, LOGON_TASK_NAME):
        result = _run_schtasks(["schtasks", "/Delete", "/F", "/TN", task_name])
        status = "removed" if result.returncode == 0 else "not found or not removed"
        print(f"Windows scheduled task {status}: {task_name}")
    return 0


def _run_schtasks(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, check=False, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def _print_failure(result: subprocess.CompletedProcess[str]) -> None:
    if result.returncode == 0:
        return
    message = result.stderr.strip() or result.stdout.strip()
    if message:
        print(message)
