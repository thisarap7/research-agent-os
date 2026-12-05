"""Completed-handoff to Obsidian Work/<project>/ dated note bridge (stdlib-only)."""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import re
import time

from handoff_dispatch import looks_p3, looks_secret
from rebuild_work_index import rebuild_index

DEFAULT_PROJECTS_JSON = Path.home() / "AppData" / "Local" / "hermes" / "integrations" / "projects.json"

_EXPLICIT_PROJECT_RE = re.compile(r"(?im)^(?:\s*project\s*:\s*|\bprj_)([a-z0-9][a-z0-9_-]{1,60})\b")
_PRJ_TOKEN_RE = re.compile(r"\bprj_([a-z0-9][a-z0-9_-]{1,60})\b", re.IGNORECASE)
_ARTIFACT_RE = re.compile(r"(?im)(?:artifact|prep_artifact)\s*:\s*([^\r\n\]|]+)")


def _sanitize_slug(raw: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", (raw or "").strip().lower()).strip("-_")
    return cleaned[:64] or "general"


def load_known_project_slugs(projects_json_path: Path | None = None) -> list[str]:
    p = Path(projects_json_path) if projects_json_path else DEFAULT_PROJECTS_JSON
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        slugs = []
        for proj in data.get("projects") or []:
            s = str(proj.get("slug") or "").strip().lower()
            if s:
                slugs.append(s)
        return sorted(set(slugs), key=len, reverse=True)
    except Exception:
        return []


def extract_project_slug(text: str, projects_json_path: Path | None = None) -> str:
    """Resolve project slug from explicit marker, prj_<slug>, or known projects.json slugs."""
    raw = text or ""
    m = _EXPLICIT_PROJECT_RE.search(raw)
    if m:
        return _sanitize_slug(m.group(1))
    m2 = _PRJ_TOKEN_RE.search(raw)
    if m2:
        return _sanitize_slug(m2.group(1))

    lowered = raw.lower()
    for slug in load_known_project_slugs(projects_json_path):
        if re.search(rf"(?<![a-z0-9_-]){re.escape(slug)}(?![a-z0-9_-])", lowered):
            return _sanitize_slug(slug)
    return "general"


def trim_words(text: str, max_words: int = 120) -> str:
    words = (text or "").split()
    if len(words) <= max_words:
        return " ".join(words)
    return " ".join(words[:max_words]) + " ..."


def _extract_linked_files(item: dict) -> list[str]:
    files: list[str] = []
    prep = str(item.get("prep_artifact") or "").strip()
    if prep:
        files.append(prep)
    combined = f"{item.get('message', '')}\n{item.get('output', '')}"
    for m in _ARTIFACT_RE.finditer(combined):
        cand = m.group(1).strip().strip("\"'")
        if cand and cand not in files:
            files.append(cand)
    return files[:8]


def _yaml_quote(text: str) -> str:
    return '"' + (text or "").replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ").strip() + '"'


def write_completed_handoff_note(
    item: dict,
    agent: str,
    work_dir: Path,
    *,
    projects_json_path: Path | None = None,
    now_dt: datetime | None = None,
) -> dict:
    """Write a P3-screened dated note to Work/<project>/YYYY-MM-DD HHMM <agent>.md without overwriting."""
    hid = int(item["id"])
    sender = str(item.get("sender") or "unknown")
    message = str(item.get("message") or "").strip()
    output = str(item.get("output") or "").strip()
    combined = f"{message}\n{output}"

    if looks_p3(combined):
        return {"status": "blocked_p3", "handoff_id": hid}
    if looks_secret(combined):
        return {"status": "blocked_secret", "handoff_id": hid}

    slug = extract_project_slug(combined, projects_json_path=projects_json_path)
    dt = now_dt or datetime.now()
    proj_dir = Path(work_dir) / slug
    proj_dir.mkdir(parents=True, exist_ok=True)

    base_name = f"{dt.strftime('%Y-%m-%d %H%M')} {agent}"
    note_path = proj_dir / f"{base_name}.md"
    if note_path.exists():
        note_path = proj_dir / f"{base_name}-{hid}.md"
    if note_path.exists():
        note_path = proj_dir / f"{base_name}-{hid}-{time.time_ns() % 10000}.md"

    files = _extract_linked_files(item)
    req_short = trim_words(message, 45)
    res_short = trim_words(output or "(marked done without output text)", 75)
    body = (
        f"## Handoff #{hid} (`{sender}` -> `{agent}`)\n\n"
        f"- **Request:** {req_short}\n"
        f"- **Result:** {res_short}\n"
    )
    if len(body.split()) >= 150:
        body = trim_words(body, 140)

    lines = [
        "---",
        f"project: {slug}",
        f"agent: {agent}",
        "status: done",
        f"next_action: {_yaml_quote(f'Review handoff #{hid} outcome if needed')}",
    ]
    if files:
        lines.append("files:")
        for fp in files:
            lines.append(f"  - {_yaml_quote(fp)}")
    else:
        lines.append("files: []")
    lines.extend([
        f"updated: {dt.strftime('%Y-%m-%d %H:%M')}",
        f"handoff_id: {hid}",
        "---",
        "",
        body,
    ])

    tmp = note_path.with_name(f".{note_path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    tmp.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(tmp, note_path)

    rebuild_index(Path(work_dir))
    return {"status": "written", "handoff_id": hid, "project": slug, "note_path": str(note_path)}
