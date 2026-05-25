"""Optional Codex Desktop app monkey patch.

The normal repair modifies Codex's global-state JSON. This patch makes Codex's
own startup path rebuild missing sidebar roots from local thread history before
the sidebar asks for Projects, which avoids a background cron-style repair loop.
"""

from __future__ import annotations

import json
import os
import platform
import plistlib
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from .asar_archive import AsarHeader, iter_file_paths, read_header, read_header_hash, read_packed_file, rewrite_archive

PATCH_MARKER = "__codexSidebarProjectRepair"
PATCH_VERSION = "0.3.3"
MAIN_FILE_PREFIX = ".vite/build/main-"
MAIN_FILE_SUFFIX = ".js"
STATE_CONSTRUCTOR_NEEDLE = "this.filePath=e,this.state=br(this.filePath),this.persistDebounced="
STATE_CONSTRUCTOR_REPLACEMENT = (
    "this.filePath=e,this.state=__codexSidebarProjectRepair(this.filePath,br(this.filePath)),"
    "this.persistDebounced="
)
HELPER_INSERT_NEEDLE = "var _r=class{state;filePath;persistDebounced;"


@dataclass(frozen=True)
class AppPatchResult:
    asar_path: Path
    backup_path: Path | None
    info_plist_backup_path: Path | None
    main_file: str
    already_patched: bool
    integrity_updated: bool


@dataclass(frozen=True)
class AppPatchRestoreResult:
    asar_path: Path
    restored_from: Path | None
    info_plist_restored_from: Path | None
    was_patched: bool


def default_app_asar_path() -> Path | None:
    system = platform.system()
    if system == "Darwin":
        path = Path("/Applications/Codex.app/Contents/Resources/app.asar")
        return path if path.exists() else None
    if system == "Windows":
        candidates = []
        local_app_data = os.environ.get("LOCALAPPDATA")
        program_files = os.environ.get("ProgramFiles")
        if local_app_data:
            candidates.extend(
                [
                    Path(local_app_data) / "Programs" / "Codex" / "resources" / "app.asar",
                    Path(local_app_data) / "Codex" / "resources" / "app.asar",
                ]
            )
            candidates.extend(Path(local_app_data).glob("Codex/app-*/resources/app.asar"))
        if program_files:
            candidates.append(Path(program_files) / "Codex" / "resources" / "app.asar")
        return next((path for path in candidates if path.exists()), None)
    return None


def install_app_patch(asar_path: Path, codex_home: Path) -> AppPatchResult:
    asar_path = asar_path.expanduser().resolve()
    parsed = read_header(asar_path)
    main_file, main_source = _find_main_file(asar_path, parsed)
    if PATCH_MARKER in main_source:
        upgraded_source = _upgrade_patched_main_source(main_source)
        latest_backup = _latest_backup(codex_home, asar_path)
        if upgraded_source != main_source:
            if latest_backup is None:
                latest_backup = _backup_asar(asar_path, codex_home)
            rewrite_archive(asar_path, asar_path, {main_file: upgraded_source.encode("utf-8")})
            info_backup_path, _integrity_updated = _ensure_macos_asar_integrity(asar_path, codex_home)
            _write_patch_manifest(
                codex_home,
                asar_path,
                latest_backup,
                info_backup_path or _latest_info_plist_backup(codex_home, asar_path),
                main_file,
            )
            return AppPatchResult(
                asar_path=asar_path,
                backup_path=None,
                info_plist_backup_path=info_backup_path,
                main_file=main_file,
                already_patched=False,
                integrity_updated=True,
            )

        info_backup_path, integrity_updated = _ensure_macos_asar_integrity(asar_path, codex_home)
        if latest_backup is not None:
            _write_patch_manifest(
                codex_home,
                asar_path,
                latest_backup,
                info_backup_path or _latest_info_plist_backup(codex_home, asar_path),
                main_file,
            )
        return AppPatchResult(
            asar_path=asar_path,
            backup_path=None,
            info_plist_backup_path=info_backup_path,
            main_file=main_file,
            already_patched=True,
            integrity_updated=integrity_updated,
        )

    patched_source = _patch_main_source(main_source)
    backup_path = _backup_asar(asar_path, codex_home)
    rewrite_archive(asar_path, asar_path, {main_file: patched_source.encode("utf-8")})
    info_backup_path, _integrity_updated = _ensure_macos_asar_integrity(asar_path, codex_home)
    _write_patch_manifest(codex_home, asar_path, backup_path, info_backup_path, main_file)
    return AppPatchResult(
        asar_path=asar_path,
        backup_path=backup_path,
        info_plist_backup_path=info_backup_path,
        main_file=main_file,
        already_patched=False,
        integrity_updated=True,
    )


def uninstall_app_patch(asar_path: Path, codex_home: Path) -> AppPatchRestoreResult:
    asar_path = asar_path.expanduser().resolve()
    parsed = read_header(asar_path)
    _main_file, main_source = _find_main_file(asar_path, parsed)
    if PATCH_MARKER not in main_source:
        return AppPatchRestoreResult(asar_path=asar_path, restored_from=None, info_plist_restored_from=None, was_patched=False)

    backup_path = _latest_backup(codex_home, asar_path)
    if backup_path is None:
        raise SystemExit(f"No app.asar backup found under {_backup_dir(codex_home)}")
    shutil.copy2(backup_path, asar_path)
    info_backup_path = _latest_info_plist_backup(codex_home, asar_path)
    if info_backup_path is not None:
        info_plist_path = _macos_info_plist_path(asar_path)
        if info_plist_path is not None:
            shutil.copy2(info_backup_path, info_plist_path)
    else:
        _ensure_macos_asar_integrity(asar_path, codex_home)
    return AppPatchRestoreResult(
        asar_path=asar_path,
        restored_from=backup_path,
        info_plist_restored_from=info_backup_path,
        was_patched=True,
    )


def _find_main_file(asar_path: Path, parsed: AsarHeader) -> tuple[str, str]:
    header = parsed.header
    matches = [
        path
        for path in iter_file_paths(header)
        if path.startswith(MAIN_FILE_PREFIX) and path.endswith(MAIN_FILE_SUFFIX)
    ]
    for path in matches:
        source = read_packed_file(asar_path, parsed, path).decode("utf-8")
        if STATE_CONSTRUCTOR_NEEDLE in source or PATCH_MARKER in source:
            return path, source
    raise SystemExit("Could not find the Codex main bundle pattern to patch. The app version may have changed.")


def _patch_main_source(source: str) -> str:
    if source.count(STATE_CONSTRUCTOR_NEEDLE) != 1:
        raise SystemExit("Could not patch Codex global-state startup safely: constructor pattern changed.")
    if HELPER_INSERT_NEEDLE not in source:
        raise SystemExit("Could not patch Codex global-state startup safely: insert pattern changed.")
    source = source.replace(STATE_CONSTRUCTOR_NEEDLE, STATE_CONSTRUCTOR_REPLACEMENT, 1)
    return source.replace(HELPER_INSERT_NEEDLE, _helper_source() + HELPER_INSERT_NEEDLE, 1)


def _upgrade_patched_main_source(source: str) -> str:
    helper_start = source.find(f"function {PATCH_MARKER}(")
    helper_end = source.find(HELPER_INSERT_NEEDLE, helper_start)
    if helper_start < 0 or helper_end < 0:
        return source
    return source[:helper_start] + _helper_source() + source[helper_end:]


def _helper_source() -> str:
    return r'''
function __codexSidebarProjectRepair(statePath,state){try{if(!statePath||!String(statePath).endsWith(`.codex-global-state.json`))return state;let home=i.dirname(statePath),rootsKey=`electron-saved-workspace-roots`,orderKey=`project-order`,activeKey=`active-workspace-roots`,projectlessKey=`projectless-thread-ids`,hintsKey=`thread-workspace-root-hints`,projectlessIds=Array.isArray(state.get(projectlessKey))?new Set(state.get(projectlessKey).filter(e=>typeof e==`string`)):new Set,userHome=typeof r.homedir==`function`?i.resolve(r.homedir()):null,norm=e=>typeof e==`string`&&e.trim()?i.resolve(e):null,oldRoots=Array.isArray(state.get(rootsKey))?state.get(rootsKey).map(norm).filter(Boolean):[],oldOrder=Array.isArray(state.get(orderKey))?state.get(orderKey).map(norm).filter(Boolean):[],rawHints=state.get(hintsKey),hints=rawHints&&typeof rawHints==`object`&&!Array.isArray(rawHints)?{...rawHints}:{};let Database;try{Database=require(`better-sqlite3`)}catch{return state}let dbFiles=[];try{dbFiles=o.readdirSync(home).filter(e=>/^state_.*\.sqlite$/.test(e)).map(e=>i.join(home,e)).filter(e=>o.existsSync(e))}catch{return state}let bestDb=null,bestUpdated=-1;for(let dbFile of dbFiles)try{let db=new Database(dbFile,{readonly:!0,fileMustExist:!0});try{let last=db.prepare(`SELECT COALESCE(MAX(updated_at),0) AS last FROM threads`).get()?.last??0;if(last>bestUpdated){bestUpdated=last;bestDb=db.name}}finally{db.close()}}catch{}if(!bestDb)return state;let rows=[];try{let db=new Database(bestDb,{readonly:!0,fileMustExist:!0});try{rows=db.prepare(`SELECT id,cwd,archived,updated_at FROM threads WHERE cwd IS NOT NULL AND cwd != ''`).all()}finally{db.close()}}catch{return state}let byPath=new Map,kept=[];for(let row of rows){if(row.archived||projectlessIds.has(String(row.id)))continue;let cwd=norm(String(row.cwd));if(!cwd||userHome&&cwd===userHome)continue;try{if(!o.statSync(cwd).isDirectory())continue}catch{continue}kept.push({id:String(row.id),cwd});let entry=byPath.get(cwd)??{last:0};entry.last=Math.max(entry.last,Number(row.updated_at)||0);byPath.set(cwd,entry)}let discovered=[...byPath.entries()].sort((a,b)=>b[1].last-a[1].last).map(e=>e[0]),dedupe=items=>{let seen=new Set,out=[];for(let item of items)item&&!seen.has(item)&&(seen.add(item),out.push(item));return out},roots=dedupe([...discovered,...oldRoots]),order=dedupe([...discovered,...(oldOrder.length?oldOrder:oldRoots)]),chooseRoot=cwd=>{let matches=roots.filter(root=>cwd===root||cwd.startsWith(root.replace(/[\\/]+$/,``)+i.sep));return matches.length?matches.sort((a,b)=>b.length-a.length)[0]:null};for(let item of kept){let root=chooseRoot(item.cwd);root&&(hints[item.id]=root)}let rootsChanged=JSON.stringify(oldRoots)!==JSON.stringify(roots),orderChanged=JSON.stringify(oldOrder)!==JSON.stringify(order),hintsChanged=JSON.stringify(rawHints??{})!==JSON.stringify(hints);if(rootsChanged||orderChanged||hintsChanged){state.set(rootsKey,roots),state.set(orderKey,order);let active=Array.isArray(state.get(activeKey))?state.get(activeKey).map(norm).filter(Boolean):[];active.length&&active.some(e=>roots.includes(e))?state.set(activeKey,active):roots.length&&state.set(activeKey,[roots[0]]),state.set(hintsKey,hints);try{Cr(statePath,state)}catch{}}}catch{}return state}
'''.lstrip()


def _backup_asar(asar_path: Path, codex_home: Path) -> Path:
    backup_dir = _backup_dir(codex_home)
    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = backup_dir / f"app.asar.{timestamp}.bak"
    shutil.copy2(asar_path, backup_path)
    return backup_path


def _ensure_macos_asar_integrity(asar_path: Path, codex_home: Path) -> tuple[Path | None, bool]:
    info_plist_path = _macos_info_plist_path(asar_path)
    if info_plist_path is None or not info_plist_path.exists():
        return None, False

    plist = plistlib.loads(info_plist_path.read_bytes())
    if not isinstance(plist, dict):
        return None, False
    integrity = plist.setdefault("ElectronAsarIntegrity", {})
    if not isinstance(integrity, dict):
        integrity = {}
        plist["ElectronAsarIntegrity"] = integrity
    resource_key = "Resources/app.asar"
    resource = integrity.setdefault(resource_key, {})
    if not isinstance(resource, dict):
        resource = {}
        integrity[resource_key] = resource

    expected_hash = read_header_hash(asar_path)
    if resource.get("hash") == expected_hash and resource.get("algorithm") == "SHA256":
        return None, False

    backup_path = _backup_info_plist(info_plist_path, codex_home)
    resource["algorithm"] = "SHA256"
    resource["hash"] = expected_hash
    info_plist_path.write_bytes(plistlib.dumps(plist, sort_keys=False))
    return backup_path, True


def _macos_info_plist_path(asar_path: Path) -> Path | None:
    if platform.system() != "Darwin":
        return None
    if asar_path.name != "app.asar" or asar_path.parent.name != "Resources":
        return None
    contents_dir = asar_path.parent.parent
    if contents_dir.name != "Contents":
        return None
    return contents_dir / "Info.plist"


def _backup_info_plist(info_plist_path: Path, codex_home: Path) -> Path:
    backup_dir = _backup_dir(codex_home)
    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_path = backup_dir / f"Info.plist.{timestamp}.bak"
    shutil.copy2(info_plist_path, backup_path)
    return backup_path


def _backup_dir(codex_home: Path) -> Path:
    return codex_home.expanduser() / "app-patch-backups"


def _manifest_path(codex_home: Path) -> Path:
    return _backup_dir(codex_home) / "latest.json"


def _write_patch_manifest(
    codex_home: Path,
    asar_path: Path,
    backup_path: Path,
    info_plist_backup_path: Path | None,
    main_file: str,
) -> None:
    manifest = {
        "patchVersion": PATCH_VERSION,
        "asarPath": str(asar_path),
        "backupPath": str(backup_path),
        "infoPlistBackupPath": str(info_plist_backup_path) if info_plist_backup_path is not None else None,
        "mainFile": main_file,
        "createdAt": datetime.now().isoformat(timespec="seconds"),
    }
    _manifest_path(codex_home).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")


def _latest_backup(codex_home: Path, asar_path: Path) -> Path | None:
    manifest_path = _manifest_path(codex_home)
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            manifest = {}
        backup = Path(str(manifest.get("backupPath", ""))).expanduser()
        if str(Path(str(manifest.get("asarPath", ""))).expanduser()) == str(asar_path) and backup.exists():
            return backup
    backups = sorted(_backup_dir(codex_home).glob("app.asar.*.bak"), key=lambda path: path.stat().st_mtime, reverse=True)
    return backups[0] if backups else None


def _latest_info_plist_backup(codex_home: Path, asar_path: Path) -> Path | None:
    manifest_path = _manifest_path(codex_home)
    if manifest_path.exists():
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            manifest = {}
        backup_value = manifest.get("infoPlistBackupPath")
        backup = Path(str(backup_value)).expanduser() if backup_value else None
        if str(Path(str(manifest.get("asarPath", ""))).expanduser()) == str(asar_path) and backup and backup.exists():
            return backup
    backups = sorted(_backup_dir(codex_home).glob("Info.plist.*.bak"), key=lambda path: path.stat().st_mtime, reverse=True)
    return backups[0] if backups else None
