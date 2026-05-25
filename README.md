# Codex Sidebar Project Repair

Recover missing Codex Desktop `Projects` sidebar entries from local thread history.

This utility is for the failure mode where Codex Desktop still has your local
thread history under `~/.codex`, but the left sidebar suddenly shows only a few
projects, or no projects, after a login change, restart, app update, or local
state refresh.

## Status

- macOS: implemented and verified by the maintainer.
- Windows: implemented with Task Scheduler support, covered by CI smoke/unit tests, but not yet verified by the maintainer against a real Windows Codex Desktop install.
- Linux: manual dry-run/apply should work if Codex uses the same `~/.codex` layout; auto-fix installer is not implemented.

This is an unofficial third-party utility and is not affiliated with OpenAI.

## What it does

Codex Desktop keeps local sidebar state separately from its local thread
database. When sidebar state loses project roots, the thread database can still
contain the real project folders in each thread's `cwd` field.

This tool:

- reads Codex's local `state_*.sqlite` thread database
- finds real project folders from historical thread `cwd` values
- merges missing folders into `.codex-global-state.json`
- preserves existing sidebar order by default
- skips noisy projectless/generated threads by default
- skips the home directory by default to avoid fake mega-projects
- creates a timestamped backup before every write
- optionally installs a platform-native self-healing task

This tool does not:

- patch `Codex.app`, `app.asar`, or application bundles
- bypass app signatures or auto-updates
- upload data or require network access at runtime
- print or inspect thread contents

## Repo structure

The source is intentionally not one giant script:

```text
codex_sidebar_project_repair/
  cli.py              # argument parsing, output, UX
  core.py             # shared repair algorithm, platform-neutral
  process.py          # Codex-running detection
  auto_fix.py         # shared auto-fix dispatch and command building
  macos_auto_fix.py   # macOS LaunchAgent install/uninstall
  windows_auto_fix.py # Windows Task Scheduler install/uninstall
  __main__.py         # python -m entrypoint
fix_codex_sidebar_projects.py # tiny compatibility wrapper
```

macOS and Windows behavior lives in separate files. The actual repair logic is
shared and DRY.

## Quick start: macOS verified

Clone and run a dry run first. Dry run changes nothing.

```bash
git clone https://github.com/tonyabracadabra/codex-sidebar-project-repair.git
cd codex-sidebar-project-repair
python3 -m codex_sidebar_project_repair
```

If the output looks right, quit Codex Desktop and apply the repair:

```bash
python3 -m codex_sidebar_project_repair --apply
```

Reopen Codex Desktop. Missing local projects should be back in the sidebar.

Optional: install self-healing mode:

```bash
python3 -m codex_sidebar_project_repair --install-auto-fix
```

On macOS this installs a LaunchAgent at:

```text
~/Library/LaunchAgents/com.local.codex-sidebar-project-repair.plist
```

It runs at login, watches Codex's global state file, and checks periodically
with a 5-minute fallback interval by default. It uses safe automation defaults:

```text
--apply --skip-if-running --quiet
```

That means it will not write while Codex Desktop appears to be running.

Uninstall:

```bash
python3 -m codex_sidebar_project_repair --uninstall-auto-fix
```

## Quick start: Windows implemented, not maintainer-verified

Windows support is implemented for the standard Codex home location:

```text
C:\Users\you\.codex
```

Run a dry run from PowerShell or Windows Terminal:

```powershell
git clone https://github.com/tonyabracadabra/codex-sidebar-project-repair.git
cd codex-sidebar-project-repair
py -m codex_sidebar_project_repair
```

If the output looks right, quit Codex Desktop and apply:

```powershell
py -m codex_sidebar_project_repair --apply
```

Optional: install self-healing mode with Windows Task Scheduler:

```powershell
py -m codex_sidebar_project_repair --install-auto-fix
```

This creates two scheduled tasks:

```text
Codex Sidebar Project Repair
Codex Sidebar Project Repair Logon
```

Uninstall:

```powershell
py -m codex_sidebar_project_repair --uninstall-auto-fix
```

Important: Windows support is engineered and CI-smoke-tested, but it has not yet
been verified by the maintainer on a real Windows Codex Desktop install. Please
run dry-run first and open an issue with the output if anything looks off.

## Install as a command

You can also install directly from GitHub:

```bash
python3 -m pip install --user git+https://github.com/tonyabracadabra/codex-sidebar-project-repair.git
codex-sidebar-repair
```

On Windows:

```powershell
py -m pip install --user git+https://github.com/tonyabracadabra/codex-sidebar-project-repair.git
py -m codex_sidebar_project_repair
```

If your shell cannot find `codex-sidebar-repair`, use the module form:

```bash
python3 -m codex_sidebar_project_repair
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
  thread cwd candidates: 10
  config project candidates: 0
  skipped projectless cwd: 7
  skipped home cwd: 1
  skipped missing cwd: 0

Will add to sidebar roots
  /Users/you/my-project  source=threads active=2 total=2 last=2026-05-21 13:07:18

Will add 1 paths to project order.

Dry-run only. Re-run with --apply after quitting Codex Desktop to write changes.
```

## Common commands

```bash
# Dry run only. No files are changed.
python3 -m codex_sidebar_project_repair

# Apply after quitting Codex Desktop.
python3 -m codex_sidebar_project_repair --apply

# Put newest projects first instead of preserving existing sidebar order.
python3 -m codex_sidebar_project_repair --order recent-first --apply

# Also include [projects.*] entries from ~/.codex/config.toml.
python3 -m codex_sidebar_project_repair --include-config-projects --apply

# Include missing folders that no longer exist on disk.
python3 -m codex_sidebar_project_repair --include-missing --apply

# Include your home directory if Codex has threads rooted there.
python3 -m codex_sidebar_project_repair --include-home --apply

# Install platform-native self-healing.
python3 -m codex_sidebar_project_repair --install-auto-fix

# Uninstall platform-native self-healing.
python3 -m codex_sidebar_project_repair --uninstall-auto-fix
```

## Options

| Option | What it does |
| --- | --- |
| `--apply` | Write changes. Without this, the tool is dry-run only. |
| `--codex-home PATH` | Use a custom Codex home instead of `~/.codex` or `CODEX_HOME`. |
| `--state-db PATH` | Use a specific `state_*.sqlite` file. |
| `--include-archived` | Include paths that only appear in archived threads. |
| `--include-projectless` | Include Codex projectless/generated thread directories. Off by default. |
| `--include-home` | Include your home directory if it appears as a thread cwd. Off by default. |
| `--include-config-projects` | Also include `[projects.*]` entries from `config.toml`. |
| `--include-missing` | Keep paths even if the folder no longer exists on disk. |
| `--order existing-first` | Preserve existing sidebar order, then append recovered projects. Default. |
| `--order recent-first` | Put most recently active recovered projects first. |
| `--limit N` | Add at most `N` discovered thread cwd paths. |
| `--allow-running` | Allow writes while Codex appears to be running. Not recommended. |
| `--skip-if-running` | Exit successfully instead of failing if Codex is running. Used by auto-fix. |
| `--quiet` | Print only errors or apply results. |
| `--install-auto-fix` | Install macOS LaunchAgent or Windows scheduled tasks. |
| `--uninstall-auto-fix` | Remove the platform-native self-healing task. |
| `--auto-fix-interval SECONDS` | Change the self-healing check interval. Default is 300 seconds. |

## Safety and recovery

Every apply creates a backup named like:

```text
.codex-global-state.json.bak-YYYYMMDD-HHMMSS
```

To undo a write, quit Codex Desktop and restore the backup:

```bash
cp ~/.codex/.codex-global-state.json.bak-YYYYMMDD-HHMMSS ~/.codex/.codex-global-state.json
```

Windows PowerShell equivalent:

```powershell
Copy-Item "$env:USERPROFILE\.codex\.codex-global-state.json.bak-YYYYMMDD-HHMMSS" "$env:USERPROFILE\.codex\.codex-global-state.json"
```

Then reopen Codex Desktop.

## AI agent instructions

If an AI coding agent is using this repo, follow this sequence:

1. Never patch Codex Desktop application files.
2. Run `python -m codex_sidebar_project_repair` first and inspect the dry-run.
3. Tell the user exactly which paths would be added.
4. Ask the user to quit Codex Desktop before applying.
5. Run `python -m codex_sidebar_project_repair --apply` only after dry-run looks correct.
6. Use `--install-auto-fix` only when the user wants ongoing self-healing.
7. Mention that macOS is verified and Windows is implemented but not maintainer-verified.

## Why not patch Codex.app directly?

Patching the app bundle can break code signing and can be overwritten by app
updates. Repairing local state is safer, smaller, reversible, and easier for
friends or teammates to reuse.

## Troubleshooting

If dry-run finds nothing, try optional sources/filters:

```bash
python3 -m codex_sidebar_project_repair --include-config-projects
python3 -m codex_sidebar_project_repair --include-archived
python3 -m codex_sidebar_project_repair --include-projectless
python3 -m codex_sidebar_project_repair --include-home
```

If Codex is open during apply, the tool normally refuses to write. Quit Codex
Desktop and run the command again.

macOS self-healing logs live here:

```text
~/Library/Logs/codex-sidebar-project-repair.log
~/Library/Logs/codex-sidebar-project-repair.err.log
```

## Public context

OpenAI's Codex docs describe projects and conversation history as living in the
left sidebar. Public `openai/codex` reports also describe local history existing
in SQLite while sidebar search/projects are empty, for example:

- https://github.com/openai/codex/issues/19290
- https://github.com/openai/codex/issues/19873

## Development

```bash
python3 -m compileall -q codex_sidebar_project_repair fix_codex_sidebar_projects.py
python3 -m unittest discover -s tests
python3 -m codex_sidebar_project_repair --help
```
