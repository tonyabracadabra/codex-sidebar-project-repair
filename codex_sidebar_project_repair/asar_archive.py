"""Small ASAR reader/writer used by the optional Codex app patcher.

It intentionally supports the subset needed here: parse an existing archive,
replace selected packed files, preserve unpacked file entries, and rewrite the
archive with corrected offsets/sizes/integrity metadata.
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

_HEADER_PREFIX_SIZE = 16
_INTEGRITY_BLOCK_SIZE = 4 * 1024 * 1024


@dataclass(frozen=True)
class AsarHeader:
    header: dict[str, Any]
    content_start: int


def read_header(path: Path) -> AsarHeader:
    with path.open("rb") as handle:
        prefix = handle.read(_HEADER_PREFIX_SIZE)
        if len(prefix) != _HEADER_PREFIX_SIZE:
            raise ValueError(f"Invalid ASAR header in {path}")
        first, _pickle_size, _json_with_size, json_size = struct.unpack("<IIII", prefix)
        if first != 4 or json_size <= 0:
            raise ValueError(f"Unsupported ASAR header in {path}")
        raw_header = handle.read(json_size)
    header = json.loads(raw_header.decode("utf-8"))
    if not isinstance(header, dict) or not isinstance(header.get("files"), dict):
        raise ValueError(f"Invalid ASAR file tree in {path}")
    content_start = _HEADER_PREFIX_SIZE + json_size + _padding_for(json_size)
    return AsarHeader(header=header, content_start=content_start)


def read_header_hash(path: Path) -> str:
    """Return Electron's ASAR integrity hash: SHA-256 of the raw header JSON."""
    with path.open("rb") as handle:
        prefix = handle.read(_HEADER_PREFIX_SIZE)
        if len(prefix) != _HEADER_PREFIX_SIZE:
            raise ValueError(f"Invalid ASAR header in {path}")
        first, _pickle_size, _json_with_size, json_size = struct.unpack("<IIII", prefix)
        if first != 4 or json_size <= 0:
            raise ValueError(f"Unsupported ASAR header in {path}")
        raw_header = handle.read(json_size)
    return hashlib.sha256(raw_header).hexdigest()


def iter_file_paths(header: dict[str, Any]) -> Iterator[str]:
    yield from _iter_file_paths(header, "")


def read_packed_file(archive_path: Path, parsed: AsarHeader, file_path: str) -> bytes:
    node = _get_file_node(parsed.header, file_path)
    if node.get("unpacked") is True:
        raise ValueError(f"Cannot read unpacked file from archive payload: {file_path}")
    offset = int(node["offset"])
    size = int(node["size"])
    with archive_path.open("rb") as handle:
        handle.seek(parsed.content_start + offset)
        return handle.read(size)


def rewrite_archive(original_path: Path, output_path: Path, replacements: dict[str, bytes]) -> None:
    parsed = read_header(original_path)
    header = copy.deepcopy(parsed.header)
    packed_payloads: list[bytes] = []
    offset = 0
    original_mode = original_path.stat().st_mode

    for file_path in iter_file_paths(header):
        node = _get_file_node(header, file_path)
        if node.get("unpacked") is True:
            continue
        data = replacements.get(file_path)
        if data is None:
            data = read_packed_file(original_path, parsed, file_path)
        node["size"] = len(data)
        node["offset"] = str(offset)
        if "integrity" in node:
            node["integrity"] = _integrity(data)
        packed_payloads.append(data)
        offset += len(data)

    raw_header = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    padding = b"\0" * _padding_for(len(raw_header))
    padded_header_size = len(raw_header) + len(padding)
    prefix = struct.pack("<IIII", 4, 8 + padded_header_size, 4 + padded_header_size, len(raw_header))

    output_path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{output_path.name}.", suffix=".tmp", dir=str(output_path.parent))
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(prefix)
            handle.write(raw_header)
            handle.write(padding)
            for data in packed_payloads:
                handle.write(data)
        os.replace(temp_name, output_path)
        os.chmod(output_path, original_mode)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def _iter_file_paths(node: dict[str, Any], prefix: str) -> Iterator[str]:
    files = node.get("files")
    if isinstance(files, dict):
        for name, child in files.items():
            if not isinstance(child, dict):
                continue
            child_path = f"{prefix}/{name}" if prefix else str(name)
            yield from _iter_file_paths(child, child_path)
        return
    yield prefix


def _get_file_node(header: dict[str, Any], file_path: str) -> dict[str, Any]:
    node: dict[str, Any] = header
    for part in file_path.split("/"):
        files = node.get("files")
        if not isinstance(files, dict) or part not in files or not isinstance(files[part], dict):
            raise KeyError(file_path)
        node = files[part]
    if "files" in node:
        raise KeyError(file_path)
    return node


def _padding_for(size: int) -> int:
    return (4 - (size % 4)) % 4


def _integrity(data: bytes) -> dict[str, Any]:
    blocks = [
        hashlib.sha256(data[index : index + _INTEGRITY_BLOCK_SIZE]).hexdigest()
        for index in range(0, len(data), _INTEGRITY_BLOCK_SIZE)
    ]
    if not blocks:
        blocks = [hashlib.sha256(b"").hexdigest()]
    return {
        "algorithm": "SHA256",
        "hash": hashlib.sha256(data).hexdigest(),
        "blockSize": _INTEGRITY_BLOCK_SIZE,
        "blocks": blocks,
    }
