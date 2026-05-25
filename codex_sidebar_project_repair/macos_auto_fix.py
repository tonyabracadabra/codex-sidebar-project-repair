"""macOS LaunchAgent self-healing installer."""

from __future__ import annotations

import os
import plistlib
import subprocess
from pathlib import Path
from typing import Protocol

from .auto_fix import build_auto_fix_arguments, install_repair_script

LABEL = "com.local.codex-sidebar-project-repair"


class MacAutoFixArgs(Protocol):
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


def install(args: MacAutoFixArgs) -> int:
    installed_script = install_repair_script(args)
    codex_home = Path(args.codex_home).expanduser()
    interval = max(60, int(args.auto_fix_interval))
    plist_path = _launch_agent_path()
    log_dir = Path.home() / "Library" / "Logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    _launch_agents_dir().mkdir(parents=True, exist_ok=True)

    plist = {
        "Label": LABEL,
        "ProgramArguments": build_auto_fix_arguments(args, installed_script),
        "RunAtLoad": True,
        "StartInterval": interval,
        "WatchPaths": [str(codex_home / ".codex-global-state.json")],
        "StandardOutPath": str(log_dir / "codex-sidebar-project-repair.log"),
        "StandardErrorPath": str(log_dir / "codex-sidebar-project-repair.err.log"),
    }
    plist_path.write_bytes(plistlib.dumps(plist, sort_keys=True))
    _bootout(plist_path)
    loaded = _bootstrap(plist_path)

    print(f"Installed repair script: {installed_script}")
    print(f"Installed macOS LaunchAgent: {plist_path}")
    print(f"Interval: {interval}s")
    print(f"Loaded now: {'yes' if loaded else 'no'}")
    if not loaded:
        print(f"Load manually with: launchctl load -w {plist_path}")
    return 0 if loaded else 1


def uninstall() -> int:
    plist_path = _launch_agent_path()
    _bootout(plist_path)
    if plist_path.exists():
        plist_path.unlink()
    print(f"Uninstalled macOS LaunchAgent: {plist_path}")
    return 0


def _launch_agents_dir() -> Path:
    return Path.home() / "Library" / "LaunchAgents"


def _launch_agent_path() -> Path:
    return _launch_agents_dir() / f"{LABEL}.plist"


def _bootout(plist_path: Path) -> None:
    target = f"gui/{_uid()}/{LABEL}"
    subprocess.run(["launchctl", "bootout", target], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    subprocess.run(["launchctl", "unload", str(plist_path)], check=False, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _bootstrap(plist_path: Path) -> bool:
    domain = f"gui/{_uid()}"
    result = subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)], check=False)
    if result.returncode == 0:
        subprocess.run(["launchctl", "enable", f"{domain}/{LABEL}"], check=False)
        return True
    result = subprocess.run(["launchctl", "load", "-w", str(plist_path)], check=False)
    return result.returncode == 0


def _uid() -> int:
    getuid = getattr(os, "getuid", None)
    if not callable(getuid):
        raise RuntimeError("macOS LaunchAgent installation requires os.getuid()")
    return int(getuid())
