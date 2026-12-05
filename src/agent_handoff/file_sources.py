"""Read-only file discovery and text extraction for the shared agent inbox."""

import io
from itertools import islice
import json
import os
from pathlib import Path
import re
import time
from typing import Literal
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from xml.etree import ElementTree
from zipfile import ZipFile

Source = Literal["onedrive", "obsidian", "google_drive"]
HOME = Path(__file__).resolve().parents[2]
ONEDRIVE = Path(os.environ.get("OneDrive") or Path.home() / "OneDrive")
ROOTS = {"onedrive": ONEDRIVE, "obsidian": ONEDRIVE / "callosum"}
MAX_BYTES = 20 * 1024 * 1024
TEXT_SUFFIXES = {".md", ".txt", ".csv", ".tsv", ".json", ".yaml", ".yml", ".html", ".xml", ".log", ".rst"}
EXPORT = {
    "application/vnd.google-apps.document": ("text/plain", ".txt"),
    "application/vnd.google-apps.spreadsheet": (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"
    ),
    "application/vnd.google-apps.presentation": ("application/pdf", ".pdf"),
}
DRIVE_URL = "https://www.googleapis.com/drive/v3/"
_drive_token = None
_drive_expiry = 0.0


def local_path(source, path):
    root = ROOTS[source].resolve(strict=True)
    relative = Path(path)
    if relative.anchor or any(part.startswith(".") or ":" in part for part in relative.parts):
        raise ValueError("Use a relative path within the selected source")
    target = (root / relative).resolve(strict=True)
    if not target.is_relative_to(root):
        raise ValueError("Path leaves the selected source")
    if any(part.startswith(".") for part in target.relative_to(root).parts):
        raise ValueError("Hidden paths are unavailable")
    return root, target


def request_bytes(request, max_bytes):
    try:
        with urlopen(request, timeout=25) as response:
            return response.read(max_bytes)
    except HTTPError as error:
        raise ValueError(f"Google API returned HTTP {error.code}") from None
    except URLError:
        raise ValueError("Google API could not be reached") from None


def token():
    global _drive_token, _drive_expiry
    if _drive_token and time.monotonic() < _drive_expiry:
        return _drive_token
    try:
        credentials = json.loads((HOME / "google_token.json").read_text(encoding="utf-8"))
        fields = {key: credentials[key] for key in ("client_id", "client_secret", "refresh_token")}
    except (OSError, ValueError, KeyError):
        raise ValueError("Hermes Google Drive authorization is unavailable") from None
    fields["grant_type"] = "refresh_token"
    response = json.loads(request_bytes(
        Request("https://oauth2.googleapis.com/token", data=urlencode(fields).encode()),
        65536,
    ))
    _drive_token = response["access_token"]
    _drive_expiry = time.monotonic() + max(0, response.get("expires_in", 3600) - 60)
    return _drive_token


def drive(resource, params, max_bytes=MAX_BYTES + 1):
    query = urlencode(params)
    request = Request(f"{DRIVE_URL}{resource}?{query}", headers={"Authorization": f"Bearer {token()}"})
    return request_bytes(request, max_bytes)


def drive_id(value):
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,250}", value):
        raise ValueError("Use a Google Drive item ID from list_files or search_files")
    return value


def quoted(value):
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"


def drive_list(query, limit, page):
    params = {
        "q": "trashed = false and (" + query + ")",
        "pageSize": limit,
        "fields": "nextPageToken,incompleteSearch,files(id,name,mimeType,webViewLink)",
        "includeItemsFromAllDrives": "true",
        "supportsAllDrives": "true",
    }
    if page:
        params["pageToken"] = page
    data = json.loads(drive("files", params, 512 * 1024))
    return {"items": data.get("files", []), "next_page": data.get("nextPageToken"),
            "incomplete_search": data.get("incompleteSearch", False)}


def local_items(source, folder, query, limit, page):
    root, base = local_path(source, folder)
    if not base.is_dir():
        raise ValueError("Choose a folder")
    if page and not page.isdecimal():
        raise ValueError("Use the next_page value returned by the tool")
    offset = int(page or "0")
    entries = []
    matched = 0
    scan_limit = 25000
    scanned = 0
    if query:
        directories = os.walk(base)
    else:
        children = sorted(base.iterdir(), key=lambda item: item.name.casefold())
        directories = [(base, [item.name for item in children], [])]
    for directory, folders, files in directories:
        names = sorted(folders + files, key=str.casefold)
        if query:
            folders[:] = [
                name for name in sorted(folders, key=str.casefold)
                if not name.startswith(".")
                and not (item := Path(directory, name)).is_symlink()
                and not item.is_junction()
            ]
        for name in names:
            scanned += 1
            if scanned > scan_limit:
                return {"items": entries, "next_page": None, "incomplete_search": True}
            if name.startswith(".") or query.casefold() not in name.casefold():
                continue
            item = Path(directory, name)
            relative = item.relative_to(root).as_posix()
            try:
                _, resolved = local_path(source, relative)
            except (OSError, ValueError):
                continue
            if matched >= offset:
                if len(entries) >= limit:
                    return {"items": entries, "next_page": str(offset + limit)}
                entries.append({"name": name, "path": relative,
                                "type": "folder" if resolved.is_dir() else "file"})
            matched += 1
    return {"items": entries, "next_page": None}


def list_files(source: Source, folder: str = "", limit: int = 30, page: str = "") -> dict:
    """Browse a folder. Use a relative path locally or a Google Drive folder ID."""
    limit = max(1, min(100, limit))
    if source == "google_drive":
        return drive_list(quoted(drive_id(folder or "root")) + " in parents", limit, page)
    return local_items(source, folder, "", limit, page)


def search_files(source: Source, query: str, folder: str = "", limit: int = 30, page: str = "") -> dict:
    """Find files or folders by name. Google Drive applies its native name search rules."""
    query = query.strip()
    if not query or len(query) > 200:
        raise ValueError("Enter a name search of 1 to 200 characters")
    limit = max(1, min(100, limit))
    if source == "google_drive":
        criteria = "name contains " + quoted(query)
        if folder:
            criteria += " and " + quoted(drive_id(folder)) + " in parents"
        return drive_list(criteria, limit, page)
    return local_items(source, folder, query, limit, page)


def extract_text(content, suffix, unit, max_chars):
    """Return a bounded text slice and the next page, sheet or character position."""
    if suffix == ".pdf":
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(content))
        if unit >= len(reader.pages):
            raise ValueError("PDF page index out of range")
        text = reader.pages[unit].extract_text() or ""
        return text[:max_chars], unit + 1 if unit + 1 < len(reader.pages) else None
    if suffix == ".xlsx":
        from openpyxl import load_workbook
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        try:
            if unit >= len(workbook.worksheets):
                raise ValueError("Worksheet index out of range")
            sheet = workbook.worksheets[unit]
            lines = [sheet.title]
            for row in islice(sheet.iter_rows(max_col=30, values_only=True), 100):
                values = [str(value) if value is not None else "" for value in row]
                lines.append("\t".join(values).rstrip("\t"))
            return "\n".join(lines)[:max_chars], unit + 1 if unit + 1 < len(workbook.worksheets) else None
        finally:
            workbook.close()
    if suffix == ".docx":
        with ZipFile(io.BytesIO(content)) as archive:
            member = archive.getinfo("word/document.xml")
            if member.file_size > MAX_BYTES:
                raise ValueError("Word document exceeds the extraction limit")
            document = ElementTree.fromstring(archive.read(member))
        ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
        text = "\n".join("".join(node.text or "" for node in paragraph.findall(".//w:t", ns))
                         for paragraph in document.findall(".//w:p", ns))
    else:
        text = content.decode("utf-8-sig", errors="replace")
    return text[unit:unit + max_chars], unit + max_chars if len(text) > unit + max_chars else None


def read_file(source: Source, path: str, position: int = 0, max_chars: int = 12000) -> dict:
    """Read file text. Path is a local relative path or Drive item ID. Position is zero-based."""
    max_chars = max(100, min(max_chars, 25000))
    position = max(0, position)
    if source == "google_drive":
        resource = "files/" + drive_id(path)
        meta = json.loads(drive(resource, {"fields": "name,mimeType", "supportsAllDrives": "true"}, 65536))
        name, mime = meta["name"], meta["mimeType"]
        if mime in EXPORT:
            output_mime, suffix = EXPORT[mime]
            content = drive(resource + "/export", {"mimeType": output_mime})
        else:
            suffix = Path(name).suffix.lower()
            if suffix not in TEXT_SUFFIXES | {".pdf", ".docx", ".xlsx"}:
                raise ValueError("File type is unavailable for text extraction")
            content = drive(resource, {"alt": "media", "supportsAllDrives": "true"})
    else:
        _, item = local_path(source, path)
        if not item.is_file():
            raise ValueError("Choose a file")
        name, suffix = item.name, item.suffix.lower()
        if suffix not in TEXT_SUFFIXES | {".pdf", ".docx", ".xlsx"}:
            raise ValueError("File type is unavailable for text extraction")
        with item.open("rb") as handle:
            content = handle.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise ValueError("File exceeds the 20 MiB extraction limit")
    text, next_position = extract_text(content, suffix, position, max_chars)
    return {"name": name, "text": text, "next_position": next_position}
