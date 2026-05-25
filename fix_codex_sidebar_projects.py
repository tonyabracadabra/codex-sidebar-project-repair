#!/usr/bin/env python3
"""Compatibility wrapper for the packaged CLI."""

from codex_sidebar_project_repair.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
