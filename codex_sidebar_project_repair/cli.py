"""Command-line interface for Codex sidebar project repair."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from . import __version__
from .auto_fix import install_auto_fix, uninstall_auto_fix
from .core import RepairOptions, RepairPlan, apply_repair_plan, build_repair_plan, fmt_ts
from .process import looks_like_codex_running


class HelpFormatter(argparse.ArgumentDefaultsHelpFormatter, argparse.RawDescriptionHelpFormatter):
    """Show defaults while preserving examples in the epilog."""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Restore Codex Desktop sidebar Projects from local thread history.",
        formatter_class=HelpFormatter,
        epilog="""examples:
  Dry run only. No files are changed:
    python -m codex_sidebar_project_repair

  Apply after quitting Codex Desktop:
    python -m codex_sidebar_project_repair --apply

  Install platform-native self-healing:
    python -m codex_sidebar_project_repair --install-auto-fix

  Keep noisy cwd values if you really want them:
    python -m codex_sidebar_project_repair --include-projectless --include-home
""",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument(
        "--codex-home",
        default=os.environ.get("CODEX_HOME", str(Path.home() / ".codex")),
        help="Codex home directory.",
    )
    parser.add_argument(
        "--state-db",
        default=None,
        help="Path to a specific state_*.sqlite database. Auto-detected when omitted.",
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write changes. Without this flag the script only prints a dry-run.",
    )
    parser.add_argument(
        "--include-archived",
        action="store_true",
        help="Include cwd values that only appear in archived threads.",
    )
    parser.add_argument(
        "--include-projectless",
        action="store_true",
        help="Include Codex projectless/generated thread directories.",
    )
    parser.add_argument(
        "--include-home",
        action="store_true",
        help="Include your home directory if it appears as a thread cwd. Skipped by default.",
    )
    parser.add_argument(
        "--include-config-projects",
        action="store_true",
        help="Also include paths declared under [projects.*] in config.toml.",
    )
    parser.add_argument(
        "--include-missing",
        action="store_true",
        help="Keep paths even if they do not currently exist on disk.",
    )
    parser.add_argument(
        "--order",
        choices=("existing-first", "recent-first"),
        default="existing-first",
        help="How to merge newly discovered projects with existing sidebar order.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=0,
        help="Maximum number of discovered thread cwd paths to add. 0 means no limit.",
    )
    parser.add_argument(
        "--allow-running",
        action="store_true",
        help="Allow --apply while Codex appears to be running. Normally this is blocked.",
    )
    parser.add_argument(
        "--skip-if-running",
        action="store_true",
        help="Exit successfully instead of failing when Codex is running. Useful for auto-fix mode.",
    )
    parser.add_argument("--quiet", action="store_true", help="Only print errors or apply results.")
    parser.add_argument(
        "--install-launch-agent",
        "--install-auto-fix",
        dest="install_auto_fix",
        action="store_true",
        help="Install platform-native self-healing: macOS LaunchAgent or Windows Task Scheduler.",
    )
    parser.add_argument(
        "--uninstall-launch-agent",
        "--uninstall-auto-fix",
        dest="uninstall_auto_fix",
        action="store_true",
        help="Uninstall the platform-native self-healing task.",
    )
    parser.add_argument(
        "--auto-fix-interval",
        "--launch-agent-interval",
        dest="auto_fix_interval",
        type=int,
        default=300,
        help="Self-healing check interval in seconds. Windows rounds down to whole minutes.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.install_auto_fix:
        return install_auto_fix(args)
    if args.uninstall_auto_fix:
        return uninstall_auto_fix()

    plan = build_repair_plan(
        RepairOptions(
            codex_home=Path(args.codex_home),
            state_db=Path(args.state_db).expanduser() if args.state_db else None,
            include_archived=args.include_archived,
            include_projectless=args.include_projectless,
            include_home=args.include_home,
            include_config_projects=args.include_config_projects,
            include_missing=args.include_missing,
            order=args.order,
            limit=args.limit,
        )
    )

    if not args.quiet:
        print_plan(plan, apply=args.apply)

    if not args.apply:
        if not args.quiet:
            print()
            print("Dry-run only. Re-run with --apply after quitting Codex Desktop to write changes.")
        return 0

    if looks_like_codex_running() and not args.allow_running:
        if args.skip_if_running:
            return 0
        print()
        print("Codex appears to be running. Quit Codex Desktop first, or pass --allow-running.")
        return 2

    backup_path = apply_repair_plan(plan)
    if backup_path is None:
        if not args.quiet:
            print()
            print("Nothing to change.")
        return 0

    print()
    print(f"Updated {plan.global_state_path}")
    print(f"Backup: {backup_path}")
    print("Reopen Codex Desktop to reload the sidebar.")
    return 0


def print_plan(plan: RepairPlan, *, apply: bool) -> None:
    print("Codex sidebar project repair")
    print(f"  codex_home:   {plan.codex_home}")
    print(f"  global_state: {plan.global_state_path}")
    print(f"  state_db:     {plan.db_path}")
    print(f"  mode:         {'APPLY' if apply else 'DRY-RUN'}")
    print()
    print("Current state")
    print(f"  sidebar roots: {len(plan.existing_roots)}")
    print(f"  project order: {len(plan.existing_order)}")
    print(f"  active roots:  {len(plan.active_roots)}")
    print()
    print("Discovered")
    print(f"  thread cwd candidates: {len(plan.thread_candidates)}")
    print(f"  config project candidates: {len(plan.config_candidates)}")
    print(f"  skipped projectless cwd: {len(plan.skipped_projectless)}")
    print(f"  skipped home cwd: {len(plan.skipped_home)}")
    print(f"  skipped missing cwd: {len(plan.skipped_missing)}")
    print()

    if plan.added_roots:
        print("Will add to sidebar roots")
        for path in plan.added_roots:
            candidate = plan.candidates_by_path.get(path)
            if candidate:
                print(
                    f"  {path}  source={candidate.source} active={candidate.active_threads} "
                    f"total={candidate.total_threads} last={fmt_ts(candidate.last_updated)}"
                )
            else:
                print(f"  {path}")
    else:
        print("No missing sidebar roots found.")
    print()

    if plan.added_order:
        print(f"Will add {len(plan.added_order)} paths to project order.")
    else:
        print("No missing project-order paths found.")
