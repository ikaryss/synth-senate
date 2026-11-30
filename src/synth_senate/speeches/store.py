"""Saved speech sources: each issue's kept files in one `members.zip` next to its manifest.

GovInfo publishes one ZIP per Congressional Record issue, almost all of it PDFs and
House pages. `collect speeches` keeps only the files the build reads (decisions.md D10,
"Archives") and stores them unchanged in one `members.zip` per issue folder, because
about 147,000 loose files are too many for Hugging Face. The folder's `manifest.jsonl`
has one record per kept file (URL, archive URL and member path, size, SHA-256,
retrieval time); the names inside `members.zip` are the manifest's `file` names.
"""

from __future__ import annotations

import hashlib
import io
import json
import zlib
from collections.abc import Mapping
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, BadZipFile, ZipFile, ZipInfo

from pypdf import PdfReader

from synth_senate.common.http import MANIFEST, read_manifest
from synth_senate.speeches.parse import book_key

BUNDLE = "members.zip"


class StoreError(ValueError):
    """A saved issue doesn't match its manifest: missing, changed or unsafe."""


def check_name(name: str) -> str:
    """Manifest names are relative paths inside one issue folder."""
    path = PurePosixPath(name)
    if not name or "\\" in name or path.is_absolute() or ".." in path.parts:
        raise StoreError(f"Unsafe speech source path: {name}")
    return name


def save(folder: Path, members: Mapping[str, bytes], entries: Mapping[str, Mapping]) -> None:
    """Save `members` unchanged in `folder/members.zip` and record each in the manifest.

    `entries` gives each member's provenance (url, archive_url, member_path,
    retrieved_at). A file saved before must come back byte for byte identical:
    content files never change (D10).
    """
    previous = read_manifest(folder)
    records = {}
    for name, content in members.items():
        check_name(name)
        digest = hashlib.sha256(content).hexdigest()
        if name in previous and previous[name]["sha256"] != digest:
            raise StoreError(f"Previously collected source changed: {folder / name}")
        records[name] = {
            **entries[name],
            "file": name,
            "bytes": len(content),
            "sha256": digest,
            "status": 200,
        }
    folder.mkdir(parents=True, exist_ok=True)
    if _saved_members(folder) != dict(members):
        temporary = folder / (BUNDLE + ".part")
        with ZipFile(temporary, "w") as bundle:
            for name in sorted(members):
                # Fixed timestamps: the same members always give the same zip.
                info = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
                info.compress_type = ZIP_DEFLATED
                info.external_attr = 0o644 << 16
                bundle.writestr(info, members[name], compresslevel=9)
        temporary.replace(folder / BUNDLE)
    with (folder / MANIFEST).open("a", encoding="utf-8") as stream:
        for name in sorted(records):
            if previous.get(name) != records[name]:
                stream.write(json.dumps(records[name]) + "\n")


def _saved_members(folder: Path) -> dict[str, bytes] | None:
    try:
        with ZipFile(folder / BUNDLE) as bundle:
            return {name: bundle.read(name) for name in bundle.namelist()}
    except (OSError, BadZipFile, zlib.error, EOFError):
        return None


def read(folder: Path) -> dict[str, bytes]:
    """Return every file recorded in the folder's manifest, checked against its
    size and SHA-256. Raises StoreError if anything is missing, extra or changed."""
    records = read_manifest(folder)
    path = folder / BUNDLE
    if folder.is_symlink() or path.is_symlink():
        raise StoreError(f"Unsafe speech source folder: {folder}")
    if not records:
        raise StoreError(f"Source has no manifest; run collect speeches again: {folder}")
    for name, record in records.items():
        check_name(name)
        stamp = datetime.fromisoformat(record["retrieved_at"])
        if stamp.utcoffset() != timedelta(0):
            raise StoreError(f"Source retrieval timestamp must be UTC: {folder / name}")
    if not path.is_file():
        raise StoreError(f"Source missing; run collect speeches again: {path}")
    try:
        with ZipFile(path) as bundle:
            if set(bundle.namelist()) != set(records):
                raise StoreError(f"{path} does not match its manifest")
            members = {}
            for name, record in records.items():
                content = bundle.read(name)
                digest = hashlib.sha256(content).hexdigest()
                if len(content) != record["bytes"] or digest != record["sha256"]:
                    raise StoreError(f"Source checksum changed: {path}: {name}")
                members[name] = content
    except (OSError, BadZipFile, zlib.error, EOFError) as exc:
        raise StoreError(f"Unreadable saved source {path}: {exc}") from exc
    return members


def texts(members: Mapping[str, bytes]) -> tuple[str, dict[str, str], dict[str, str]]:
    """Split an issue's members into its MODS text, its Senate HTML by granule ID,
    and the first-page text of any opening PDF by book."""
    xml = members["mods.xml"].decode("utf-8-sig")
    html = {}
    pdf_text = {}
    for name, content in members.items():
        path = PurePosixPath(name)
        if name.startswith("html/") and name.endswith(".htm"):
            html[path.stem] = content.decode("utf-8-sig")
        elif name.startswith("pdf/") and name.endswith(".pdf"):
            reader = PdfReader(io.BytesIO(content))
            if reader.pages:
                pdf_text[book_key(path.stem)] = reader.pages[0].extract_text()
    return xml, html, pdf_text
