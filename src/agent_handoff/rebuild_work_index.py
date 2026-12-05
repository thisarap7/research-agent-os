"""Zero-token Obsidian Work/index.md rebuilder & >48h stale-project detector (stdlib-only)."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import os
from pathlib import Path
import re
import sys
import time

START_MARKER = "<!-- WORK_INDEX_START -->"
END_MARKER = "<!-- WORK_INDEX_END -->"
FILENAME_TS_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[ T_-](\d{2})(\d{2})\b")


def _unquote(val: str) -> str:
    s = val.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1].replace('\\"', '"').replace("\\\\", "\\")
    if len(s) >= 2 and s[0] == "'" and s[-1] == "'":
        return s[1:-1]
    return s


def parse_frontmatter(text: str) -> tuple[dict[str, object], str]:
    """Parse simple YAML-like frontmatter without external dependencies."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, text
    end_idx = None
    for idx in range(1, len(lines)):
        if lines[idx].strip() == "---":
            end_idx = idx
            break
    if end_idx is None:
        return {}, text

    meta: dict[str, object] = {}
    current_list_key: str | None = None
    for raw in lines[1:end_idx]:
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if stripped.startswith("- ") and current_list_key is not None:
            lst = meta.setdefault(current_list_key, [])
            if isinstance(lst, list):
                lst.append(_unquote(stripped[2:]))
            continue
        current_list_key = None
        if ":" not in raw:
            continue
        key, val = raw.split(":", 1)
        key = key.strip()
        val = val.strip()
        if not val:
            meta[key] = []
            current_list_key = key
        elif val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            meta[key] = [_unquote(x) for x in inner.split(",") if x.strip()] if inner else []
        else:
            meta[key] = _unquote(val)
    body = "\n".join(lines[end_idx + 1 :]).strip()
    return meta, body


def _note_timestamp(note_path: Path, meta: dict[str, object]) -> float:
    m = FILENAME_TS_RE.match(note_path.stem)
    if m:
        try:
            dt = datetime.strptime(f"{m.group(1)} {m.group(2)}{m.group(3)}", "%Y-%m-%d %H%M")
            return dt.timestamp()
        except ValueError:
            pass
    raw_upd = str(meta.get("updated") or "").strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw_upd, fmt).timestamp()
        except ValueError:
            continue
    return note_path.stat().st_mtime


def _esc(val: object) -> str:
    return str(val or "").replace("\r", " ").replace("\n", " ").replace("|", "\\|").strip()


def scan_work_dir(work_dir: Path, *, now: float | None = None, stale_hours: float = 48.0) -> dict:
    """Scan project folders under Work/ and detect stale or un-noted work."""
    ts = time.time() if now is None else float(now)
    stale_s = float(stale_hours) * 3600.0
    projects: list[dict] = []
    stale: list[dict] = []

    if not work_dir.is_dir():
        return {"projects": projects, "stale": stale}

    for entry in sorted(work_dir.iterdir(), key=lambda p: p.name.lower()):
        if not entry.is_dir() or entry.name.startswith(".") or entry.name.startswith("_"):
            continue
        notes: list[tuple[float, Path, dict[str, object]]] = []
        other_mtimes: list[float] = []
        for f in entry.rglob("*"):
            if not f.is_file() or f.name.startswith("."):
                continue
            if f.parent == entry and f.suffix.lower() == ".md" and f.name not in ("index.md", "_template.md"):
                try:
                    meta, _ = parse_frontmatter(f.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    meta = {}
                notes.append((_note_timestamp(f, meta), f, meta))
            else:
                try:
                    other_mtimes.append(f.stat().st_mtime)
                except OSError:
                    pass

        if not notes and not other_mtimes:
            continue

        if notes:
            notes.sort(key=lambda x: (x[0], x[1].name))
            latest_ts, latest_path, meta = notes[-1]
            status = str(meta.get("status") or "in_progress").strip()
            agent = str(meta.get("agent") or "unknown").strip()
            next_action = str(meta.get("next_action") or "").strip()
            updated_disp = str(meta.get("updated") or datetime.fromtimestamp(latest_ts).strftime("%Y-%m-%d %H:%M"))
            age_h = max(0.0, (ts - latest_ts) / 3600.0)
            rel_link = f"{entry.name}/{latest_path.name}".replace(" ", "%20")
            proj_row = {
                "project": str(meta.get("project") or entry.name),
                "folder": entry.name,
                "agent": agent,
                "status": status,
                "updated": updated_disp,
                "next_action": next_action,
                "note_name": latest_path.name,
                "note_link": rel_link,
                "note_count": len(notes),
                "age_h": round(age_h, 1),
            }
            projects.append(proj_row)

            reason = None
            if status.lower() != "done" and (ts - latest_ts) > stale_s:
                reason = f"status `{status}` older than {int(stale_hours)}h ({round(age_h, 1)}h)"
            elif other_mtimes and (max(other_mtimes) - latest_ts) > stale_s:
                gap_h = round((max(other_mtimes) - latest_ts) / 3600.0, 1)
                reason = f"newer work files without handoff note ({gap_h}h gap)"
            if reason:
                stale.append({**proj_row, "reason": reason})
        else:
            newest_work = max(other_mtimes)
            age_h = max(0.0, (ts - newest_work) / 3600.0)
            proj_row = {
                "project": entry.name,
                "folder": entry.name,
                "agent": "-",
                "status": "no_note",
                "updated": datetime.fromtimestamp(newest_work).strftime("%Y-%m-%d %H:%M"),
                "next_action": "Write initial handoff note",
                "note_name": "-",
                "note_link": "",
                "note_count": 0,
                "age_h": round(age_h, 1),
            }
            projects.append(proj_row)
            if (ts - newest_work) > stale_s:
                stale.append({**proj_row, "reason": f"work files present with no handoff note ({round(age_h, 1)}h)"})

    return {"projects": projects, "stale": stale}


def render_index_section(scan: dict, *, now: float | None = None, stale_hours: float = 48.0) -> str:
    ts = time.time() if now is None else float(now)
    stamp = datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    lines = [f"_Last rebuilt: {stamp} (zero-token indexer)_", "", "## Active Projects", ""]
    projects = scan["projects"]
    if not projects:
        lines.append("_No project handoff notes yet._")
    else:
        lines.extend([
            "| Project | Latest Note | Agent | Status | Updated | Next Action |",
            "|---|---|---|---|---|---|",
        ])
        for p in projects:
            note_col = f"[{_esc(p['note_name'])}]({p['note_link']})" if p["note_link"] else "-"
            lines.append(
                f"| `{_esc(p['project'])}` | {note_col} | `{_esc(p['agent'])}` | `{_esc(p['status'])}` | {_esc(p['updated'])} | {_esc(p['next_action'])} |"
            )

    stale = scan["stale"]
    lines.extend(["", f"## Attention (>{int(stale_hours)}h without handoff note)", ""])
    if not stale:
        lines.append("- None")
    else:
        for s in stale:
            lines.append(f"- `{_esc(s['project'])}`: {s['reason']}")
    return "\n".join(lines)


def rebuild_index(work_dir: Path, *, now: float | None = None, stale_hours: float = 48.0) -> dict:
    work_dir = Path(work_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    scan = scan_work_dir(work_dir, now=now, stale_hours=stale_hours)
    body_block = render_index_section(scan, now=now, stale_hours=stale_hours)
    index_path = work_dir / "index.md"
    if index_path.is_file():
        existing = index_path.read_text(encoding="utf-8")
    else:
        existing = (
            "---\n"
            "title: Work — project handoff index\n"
            f"date: {datetime.now().strftime('%Y-%m-%d')}\n"
            "tags: [index, work]\n"
            "---\n\n"
            "# Work — Project Handoff Index\n\n"
            "Single vault entry point for active project handoffs.\n\n"
            f"{START_MARKER}\n{END_MARKER}\n"
        )

    if START_MARKER in existing and END_MARKER in existing:
        pre, rest = existing.split(START_MARKER, 1)
        _, post = rest.split(END_MARKER, 1)
        updated = f"{pre}{START_MARKER}\n{body_block}\n{END_MARKER}{post}"
    else:
        updated = existing.rstrip() + f"\n\n{START_MARKER}\n{body_block}\n{END_MARKER}\n"

    tmp = index_path.with_name(f".{index_path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    tmp.write_text(updated, encoding="utf-8")
    os.replace(tmp, index_path)
    return {"index_path": str(index_path), "project_count": len(scan["projects"]), "stale_count": len(scan["stale"])}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Rebuild Obsidian Work/index.md from dated handoff notes.")
    parser.add_argument("--work-dir", default=str(Path.home() / "Obsidian" / "notes" / "Work"))
    parser.add_argument("--stale-hours", type=float, default=48.0)
    args = parser.parse_args(argv)
    res = rebuild_index(Path(args.work_dir), stale_hours=args.stale_hours)
    print(f"Rebuilt {res['index_path']}: {res['project_count']} project(s), {res['stale_count']} stale.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
