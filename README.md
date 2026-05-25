# Codex Sidebar Project Repair

Projects disappeared from the Codex Desktop sidebar? This tool rebuilds the local
`Projects` list from Codex's own local thread history.

It is designed for the annoying failure mode where your chats and local project
history still exist under `~/.codex`, but the left sidebar only shows a few
projects, or none at all, after a login change, app restart, update, or local
state refresh.

## Why this exists

Codex Desktop keeps sidebar/project UI state locally. In the normal happy path,
that is invisible. In the broken path, the sidebar's saved workspace-root list can
lag behind the thread database that still contains your real project paths.

This script does not patch Codex.app. Instead, it safely repairs the local state
file that feeds the sidebar:

- reads `~/.codex/state_*.sqlite` for thread `cwd` history
- merges missing real folders into `~/.codex/.codex-global-state.json`
- keeps the existing sidebar order by default
- skips projectless/generated threads by default
- creates a timestamped backup before every write
- supports an optional macOS LaunchAgent for self-healing

Related public context:

- OpenAI's Codex docs describe projects and conversation history as living in the left sidebar: https://academy.openai.com/home/clubs/work-users-ynjqu/resources/codex-keeps-your-projects-and-conversation-history-in-the-left-sidebar
- Public reports in `openai/codex` describe local history existing in SQLite while sidebar search/projects are empty, for example https://github.com/openai/codex/issues/19290 and https://github.com/openai/codex/issues/19873

This is an unofficial third-party utility and is not affiliated with OpenAI.

## Quick start

Download the script:

```bash
curl -fsSL https://raw.githubusercontent.com/tonyabracadabra/codex-sidebar-project-repair/main/fix_codex_sidebar_projects.py \
  -o /tmp/fix_codex_sidebar_projects.py
chmod +x /tmp/fix_codex_sidebar_projects.py
```

Run a dry run first. This changes nothing:

```bash
python3 /tmp/fix_codex_sidebar_projects.py
```

If the output looks right, quit Codex Desktop and apply the repair:

```bash
python3 /tmp/fix_codex_sidebar_projects.py --apply
```

Reopen Codex Desktop. Your missing local projects should be back in the sidebar.

## Best UX: install self-healing mode

If this has happened more than once, install the LaunchAgent:

```bash
python3 /tmp/fix_codex_sidebar_projects.py --install-auto-fix
```

That copies the script to:

```text
~/.codex/scripts/fix_codex_sidebar_projects.py
```

and installs:

```text
~/Library/LaunchAgents/com.local.codex-sidebar-project-repair.plist
```

The LaunchAgent runs at login, watches the Codex global state file, and checks
periodically. It uses safe defaults:

```bash
--apply --skip-if-running --quiet
```

That means it will not race Codex while Codex Desktop appears to be running. It
self-heals after Codex quits, at login, or on the next scheduled check.

Uninstall it with:

```bash
~/.codex/scripts/fix_codex_sidebar_projects.py --uninstall-auto-fix
```

## Example dry-run output

```text
Codex sidebar project repair
  codex_home:   /Users/you/.codex
  global_state: /Users/you/.codex/.codex-global-state.json
  state_db:     /Users/you/.codex/state_5.sqlite
  mode:         DRY-RUN

Current state
  sidebar roots: 4
  project order: 4
  active roots:  1

Discovered
  thread cwd candidates: 11
  config project candidates: 0
  skipped projectless cwd: 7
  skipped missing cwd: 0

Will add to sidebar roots
  /Users/you/my-project  source=threads active=2 total=2 last=2026-05-21 13:07:18

Will add 1 paths to project order.

Dry-run only. Re-run with --apply after quitting Codex Desktop to write changes.
```

## Common commands

```bash
# Dry run only. No files are changed.
python3 fix_codex_sidebar_projects.py

# Apply after quitting Codex Desktop.
python3 fix_codex_sidebar_projects.py --apply

# Put newest projects first instead of preserving existing sidebar order.
python3 fix_codex_sidebar_projects.py --order recent-first --apply

# Also include [projects.*] entries from ~/.codex/config.toml.
python3 fix_codex_sidebar_projects.py --include-config-projects --apply

# Include missing folders that no longer exist on disk.
python3 fix_codex_sidebar_projects.py --include-missing --apply

# Install self-healing mode on macOS.
python3 fix_codex_sidebar_projects.py --install-auto-fix

# Uninstall self-healing mode.
python3 fix_codex_sidebar_projects.py --uninstall-auto-fix
```

## Options

| Option | What it does |
| --- | --- |
| `--apply` | Write changes. Without this, the script is dry-run only. |
| `--codex-home PATH` | Use a custom Codex home instead of `~/.codex` or `CODEX_HOME`. |
| `--state-db PATH` | Use a specific `state_*.sqlite` file. |
| `--include-archived` | Include paths that only appear in archived threads. |
| `--include-projectless` | Include Codex projectless/generated thread directories. Off by default. |
| `--include-config-projects` | Also include `[projects.*]` entries from `config.toml`. |
| `--include-missing` | Keep paths even if the folder no longer exists on disk. |
| `--order existing-first` | Preserve existing sidebar order, then append recovered projects. Default. |
| `--order recent-first` | Put most recently active recovered projects first. |
| `--limit N` | Add at most `N` discovered thread cwd paths. |
| `--allow-running` | Allow writes while Codex appears to be running. Not recommended. |
| `--skip-if-running` | Exit successfully instead of failing if Codex is running. Useful for automation. |
| `--quiet` | Print only errors or apply results. |
| `--install-auto-fix` | Install the macOS LaunchAgent self-healing mode. |
| `--uninstall-auto-fix` | Remove the LaunchAgent. |
| `--launch-agent-interval SECONDS` | Change the LaunchAgent check interval. Default is 900 seconds. |

## Safety model

- Dry-run is the default.
- The script only reads local Codex files unless `--apply` is passed.
- Every apply creates a backup named like `.codex-global-state.json.bak-YYYYMMDD-HHMMSS`.
- It does not modify `Codex.app`, `app.asar`, app signatures, or auto-update files.
- It does not require network access.
- It does not upload or print thread contents.
- It only uses Python standard-library modules.

## Restore from backup

If you want to undo a write, quit Codex Desktop and copy the backup back:

```bash
cp ~/.codex/.codex-global-state.json.bak-YYYYMMDD-HHMMSS ~/.codex/.codex-global-state.json
```

Then reopen Codex Desktop.

## FAQ

### Does this permanently fix Codex?

It permanently installs a local self-healing repair if you use
`--install-auto-fix`. It does not change Codex's source code, so an upstream
Codex fix is still the real long-term solution.

### Does it require cron?

No. On macOS, the best user experience is LaunchAgent, not cron. LaunchAgent can
run at login, watch local files, write logs, and run in the user session.

### Does it work on any macOS?

It should work on any modern macOS where Python 3 is available and Codex Desktop
uses the standard `~/.codex` layout. The LaunchAgent feature is macOS-only.

### Why not patch Codex.app directly?

Patching the app bundle can break code signing and can be overwritten by app
updates. Repairing local state is smaller, safer, and easier for friends or team
members to reuse.

### Why skip projectless threads?

Projectless/generated threads can point at generic or temporary directories. The
default behavior tries to recover real project folders without polluting the
sidebar. You can opt in with `--include-projectless`.

## Troubleshooting

If the script finds nothing:

```bash
python3 fix_codex_sidebar_projects.py --include-config-projects
python3 fix_codex_sidebar_projects.py --include-archived
python3 fix_codex_sidebar_projects.py --include-projectless
```

If Codex is open during apply, the script normally refuses to write. Quit Codex
Desktop and run the command again.

Self-healing logs live here:

```text
~/Library/Logs/codex-sidebar-project-repair.log
~/Library/Logs/codex-sidebar-project-repair.err.log
```

## Development

```bash
python3 -m py_compile fix_codex_sidebar_projects.py
python3 fix_codex_sidebar_projects.py --help
```
