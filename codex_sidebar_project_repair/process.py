"""Process inspection helpers used to avoid writing while Codex is running."""

from __future__ import annotations

import subprocess
import sys


def looks_like_codex_running() -> bool:
    platform_name = str(sys.platform)
    if platform_name == "win32":
        return _looks_like_codex_running_windows()
    return _looks_like_codex_running_posix()


def _looks_like_codex_running_windows() -> bool:
    try:
        result = subprocess.run(
            ["tasklist", "/FO", "CSV", "/NH"],
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        return False
    if result.returncode != 0:
        return False
    return any("codex" in line.lower() for line in result.stdout.splitlines())


def _looks_like_codex_running_posix() -> bool:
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

    markers = (
        "Codex.app/Contents/MacOS/Codex",
        "Codex.app/Contents/Resources/codex app-server",
        "codex app-server",
    )
    return any(marker in line for line in result.stdout.splitlines() for marker in markers)
