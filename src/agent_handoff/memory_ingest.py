"""Zero-token deterministic Markdown + holographic fact ingestor for Banda OS.

Mirrors allowlisted P0/P1 Markdown vaults into the git-synced `brain` repo with
gbrain-compatible YAML frontmatter, rebuilds Callosum Agent_Briefs/ and
Decisions/ indexes, builds a local zero-lock SQLite FTS5 mirror (`memory_index.sqlite3`)
combining Markdown pages and holographic `memory_store.db` facts, and optionally
triggers `gbrain sync` via IPC.

Strictly stdlib-only. Runs identically on Windows and Linux Mint with $0 LLM calls.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
from typing import Any

# Reuse canonical P3/secret screens when co-located; keep standalone fallbacks for Mint.
try:
    from handoff_dispatch import looks_p3, looks_secret
except ImportError:
    _P3_PATTERNS = (
        re.compile(r"\bbht\b\s*(?:no\.?|number|#|:)?\s*\d", re.IGNORECASE),
        re.compile(r"\b\d{9}\s?[vVxX]\b"),
        re.compile(r"(?<!\d)\d{12}(?!\d)"),
        re.compile(r"\b(?:nic|mrn|hospital number)\b\s*(?:no\.?|number|#|:)?\s*\w*\d{5,}", re.IGNORECASE),
    )
    _SECRET_PATTERNS = (
        re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"),
        re.compile(r"\bghp_[A-Za-z0-9]{16,}"),
        re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"),
        re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
        re.compile(r"\brefresh_token\b\s*[:=]", re.IGNORECASE),
    )

    def looks_p3(text: str) -> bool:
        return bool(text) and any(p.search(text) for p in _P3_PATTERNS)

    def looks_secret(text: str) -> bool:
        return bool(text) and any(p.search(text) for p in _SECRET_PATTERNS)


MAX_FILE_BYTES = 262144  # 256 KiB cap for clean, fast indexing

EXCLUDED_SEGMENTS = frozenset({
    "thinking",
    ".git",
    ".obsidian",
    ".stfolder",
    ".stversions",
    ".smart-env",
    "copilot",
    "evernote",
    "node_modules",
    "__pycache__",
    ".venv",
    "attachments",
})

SENSITIVE_FILENAME_RE = re.compile(
    r"(?:^|[._-])(?:\.env|env|secret|secrets|password|passwd|credentials|auth_token|oauth|bht|nic|mrn|patient_record|patient_data)(?:$|[._-])",
    re.IGNORECASE,
)

MANAGED_BRAIN_SUBDIRS = (
    "briefs",
    "decisions",
    "reading-list",
    "vault-callosum",
    "notes-work",
    "notes-hermes",
    "project-context",
)

SOURCE_TYPE_MAP = {
    "callosum_briefs": "brief",
    "callosum_decisions": "decision",
    "callosum_reading": "reference",
    "callosum_notes": "note",
    "obsidian_work": "handoff",
    "obsidian_hermes": "ops",
    "project_context": "project",
    "brain_native": "concept",
}


def default_paths() -> dict[str, Path]:
    """Return default Windows or Linux Mint paths for memory sources and targets."""
    home = Path.home()
    if os.name == "nt":
        hermes_home = home / "AppData" / "Local" / "hermes"
        callosum_root = home / "OneDrive" / "callosum"
        obsidian_notes = home / "Obsidian" / "notes"
        brain_dir = home / "brain"
        gbrain_home = home / "gbrain-shared"
        gbrain_exe = home / ".bun" / "bin" / "gbrain.exe"
        index_db = hermes_home / "integrations" / "agent-handoff" / "memory_index.sqlite3"
    else:
        hermes_home = home / ".hermes"
        callosum_root = home / "callosum"
        obsidian_notes = home / "Obsidian" / "notes"
        brain_dir = home / "brain"
        gbrain_home = home
        gbrain_exe = home / ".bun" / "bin" / "gbrain"
        index_db = hermes_home / "data" / "banda_memory_index.sqlite3"
    return {
        "home": home,
        "hermes_home": hermes_home,
        "callosum_root": callosum_root,
        "obsidian_notes": obsidian_notes,
        "brain_dir": brain_dir,
        "gbrain_home": gbrain_home,
        "gbrain_exe": gbrain_exe,
        "facts_db": hermes_home / "memory_store.db",
        "index_db": index_db,
        "context_dir": hermes_home / "integrations" / "context",
    }


def is_excluded_path(path: Path, *, root: Path | None = None) -> tuple[bool, str]:
    """Fail-closed check against Thinking/, hidden/sync dirs, symlinks, and sensitive filenames."""
    try:
        rel_parts = path.relative_to(root).parts if root else path.parts
    except ValueError:
        rel_parts = path.parts
    for seg in rel_parts[:-1]:
        low = seg.strip().lower()
        if low in EXCLUDED_SEGMENTS or low.startswith("."):
            return True, f"excluded_dir:{seg}"
    name = path.name
    if name.startswith(".") and name.lower() != ".md":
        return True, f"hidden_file:{name}"
    if name.lower().endswith(".env") or SENSITIVE_FILENAME_RE.search(path.stem):
        return True, f"sensitive_filename:{name}"
    if path.is_symlink():
        return True, "symlink"
    return False, ""


def parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    """Parse lightweight YAML frontmatter without external PyYAML dependency."""
    norm = (text or "").lstrip("\ufeff").replace("\r\n", "\n")
    if not norm.startswith("---\n"):
        return {}, norm
    end = norm.find("\n---\n", 4)
    if end < 0:
        # Also handle EOF closing delimiter
        if norm.endswith("\n---"):
            end = len(norm) - 4
            body = ""
        else:
            return {}, norm
    else:
        body = norm[end + 5:]
    raw_meta = norm[4:end]
    meta: dict[str, Any] = {}
    current_list_key: str | None = None
    for line in raw_meta.splitlines():
        if not line.strip() or line.strip().startswith("#"):
            continue
        if current_list_key and re.match(r"^\s+-\s+", line):
            val = re.sub(r"^\s+-\s+", "", line).strip().strip("\"'")
            if isinstance(meta.get(current_list_key), list):
                meta[current_list_key].append(val)
            continue
        current_list_key = None
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        k = key.strip()
        v = val.strip()
        if not v:
            meta[k] = []
            current_list_key = k
        elif v == "[]":
            meta[k] = []
        elif v.startswith("[") and v.endswith("]"):
            inner = v[1:-1].strip()
            meta[k] = [x.strip().strip("\"'") for x in inner.split(",") if x.strip()] if inner else []
        else:
            meta[k] = v.strip("\"'")
    return meta, body.lstrip("\n")


def extract_title(path: Path, meta: dict[str, Any], body: str) -> str:
    """Resolve clean human title from frontmatter, first H1 heading, or filename."""
    t = str(meta.get("title") or "").strip()
    if t:
        return t
    for line in body.splitlines():
        s = line.strip()
        if s.startswith("# "):
            return s[2:].strip()[:160]
    if path.parent.name and path.stem in ("BRIEF", "HANDOFF"):
        return f"{path.parent.name} — {path.stem}"
    return path.stem


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").strip().lower()).strip("-")
    return s[:90] or "untitled"


def make_mirror_rel(source: str, root: Path, file_path: Path) -> str:
    """Build deterministic brain-relative mirror path under one of MANAGED_BRAIN_SUBDIRS."""
    subdir_map = {
        "callosum_briefs": "briefs",
        "callosum_decisions": "decisions",
        "callosum_reading": "reading-list",
        "callosum_notes": "vault-callosum",
        "obsidian_work": "notes-work",
        "obsidian_hermes": "notes-hermes",
        "project_context": "project-context",
    }
    prefix = subdir_map[source]
    rel = file_path.relative_to(root)
    parts = [slugify(p) for p in rel.parts[:-1]]
    stem = slugify(rel.stem)
    if parts:
        return f"{prefix}/{'/'.join(parts)}/{stem}.md"
    return f"{prefix}/{stem}.md"


def format_brain_markdown(
    *,
    doc_type: str,
    title: str,
    source: str,
    origin_rel: str,
    sha256: str,
    gbrain_uri: str,
    updated: str,
    body: str,
) -> str:
    """Format deterministic gbrain-compatible Markdown with clean JSON-quoted YAML strings."""
    # Chunk hash with hyphens every 8 hex chars so 12 contiguous digits cannot trigger P3 NIC regexes.
    short_sig = "-".join(sha256[i : i + 8] for i in range(0, 24, 8))
    lines = [
        "---",
        f"type: {json.dumps(doc_type)}",
        f"title: {json.dumps(title, ensure_ascii=False)}",
        f"source: {json.dumps(source)}",
        f"origin_path: {json.dumps(origin_rel)}",
        f"gbrain_uri: {json.dumps(gbrain_uri)}",
        f"source_sig: {json.dumps(short_sig)}",
        f"updated: {json.dumps(updated)}",
        "---",
        "",
        body.rstrip(),
        "",
    ]
    return "\n".join(lines)


def _walk_markdown(root: Path, *, exclude_top_dirs: set[str] | None = None, skip_names: set[str] | None = None) -> list[Path]:
    """Safely walk root for .md files while pruning excluded directories before descending."""
    if not root.is_dir():
        return []
    found: list[Path] = []
    exclude_top = {x.lower() for x in (exclude_top_dirs or set())}
    skip_n = {x.lower() for x in (skip_names or set())}
    for cur_dir, dirs, files in os.walk(root):
        cur_path = Path(cur_dir)
        kept_dirs: list[str] = []
        for d in sorted(dirs):
            dp = cur_path / d
            dl = d.lower()
            if dl.startswith(".") or dl in EXCLUDED_SEGMENTS or dp.is_symlink():
                continue
            if cur_path == root and dl in exclude_top:
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs
        for fname in sorted(files):
            if not fname.lower().endswith(".md"):
                continue
            if fname.lower() in skip_n:
                continue
            found.append(cur_path / fname)
    return found


def collect_sources(paths: dict[str, Path]) -> list[tuple[str, Path, list[Path]]]:
    """Collect allowlisted P0/P1 files per source."""
    callosum = paths["callosum_root"]
    obs = paths["obsidian_notes"]
    ctx = paths["context_dir"]
    brain = paths["brain_dir"]

    sources: list[tuple[str, Path, list[Path]]] = []
    sources.append((
        "callosum_briefs",
        callosum / "Agent_Briefs",
        _walk_markdown(callosum / "Agent_Briefs", skip_names={"_template.md", "index.md"}),
    ))
    sources.append((
        "callosum_decisions",
        callosum / "Decisions",
        _walk_markdown(callosum / "Decisions", skip_names={"_template.md", "index.md"}),
    ))
    sources.append((
        "callosum_reading",
        callosum / "Reading List",
        _walk_markdown(callosum / "Reading List", skip_names={"_template.md", "index.md"}),
    ))
    sources.append((
        "callosum_notes",
        callosum,
        _walk_markdown(
            callosum,
            exclude_top_dirs={"Agent_Briefs", "Decisions", "Reading List", "copilot", "Evernote"},
            skip_names={"_template.md", "index.md"},
        ),
    ))
    sources.append((
        "obsidian_work",
        obs / "Work",
        _walk_markdown(obs / "Work", skip_names={"_template.md", "index.md"}),
    ))
    sources.append((
        "obsidian_hermes",
        obs / "Hermes",
        _walk_markdown(obs / "Hermes", skip_names={"_template.md", "index.md"}),
    ))
    if ctx.is_dir():
        ctx_files = [
            p for p in sorted(ctx.glob("*/*.md"))
            if p.name in ("BRIEF.md", "HANDOFF.md")
        ]
        sources.append(("project_context", ctx, ctx_files))

    # Native brain pages (not inside our managed mirror subdirs)
    if brain.is_dir():
        native_files = [
            p for p in _walk_markdown(brain, exclude_top_dirs=set(MANAGED_BRAIN_SUBDIRS), skip_names={"readme.md"})
        ]
        sources.append(("brain_native", brain, native_files))

    return sources


def rebuild_callosum_indexes(callosum_root: Path) -> dict[str, int]:
    """Deterministically rebuild Agent_Briefs/index.md and Decisions/index.md tables."""
    counts = {"briefs": 0, "decisions": 0}

    briefs_dir = callosum_root / "Agent_Briefs"
    briefs_idx = briefs_dir / "index.md"
    if briefs_dir.is_dir() and briefs_idx.is_file():
        rows: list[str] = []
        for p in sorted(briefs_dir.glob("*.md")):
            if p.name in ("_template.md", "index.md"):
                continue
            raw = p.read_text(encoding="utf-8", errors="replace")
            if looks_p3(raw) or looks_secret(raw):
                continue
            meta, _ = parse_frontmatter(raw)
            jid = meta.get("job_id") or p.stem
            proj = meta.get("project") or "-"
            owner = meta.get("owner_agent") or "-"
            plat = meta.get("platform_lock") or "any"
            st = meta.get("status") or "open"
            gate = meta.get("gate_level") or "L1"
            upd = meta.get("updated") or "-"
            rows.append(f"| `{jid}` | `{proj}` | `{owner}` | `{plat}` | `{st}` | `{gate}` | {upd} | [{p.name}]({p.name}) |")
            counts["briefs"] += 1
        if rows:
            block = (
                "| Job ID | Project | Owner | Platform | Status | Gate | Updated | Brief |\n"
                "|---|---|---|---|---|---|---|---|\n" + "\n".join(rows)
            )
        else:
            block = "_No active job briefs yet. Create one from [_template.md](_template.md)._"
        _replace_marker_block(briefs_idx, "<!-- BRIEFS_INDEX_START -->", "<!-- BRIEFS_INDEX_END -->", block)

    dec_dir = callosum_root / "Decisions"
    dec_idx = dec_dir / "index.md"
    if dec_dir.is_dir() and dec_idx.is_file():
        rows = []
        for p in sorted(dec_dir.glob("*.md")):
            if p.name in ("_template.md", "index.md"):
                continue
            raw = p.read_text(encoding="utf-8", errors="replace")
            if looks_p3(raw) or looks_secret(raw):
                continue
            meta, body = parse_frontmatter(raw)
            did = meta.get("decision_id") or p.stem
            title = extract_title(p, meta, body)
            st = meta.get("status") or "proposed"
            gate = meta.get("gate_level") or "L2"
            upd = meta.get("updated") or "-"
            rows.append(f"| `{did}` | {title} | `{st}` | `{gate}` | {upd} | [{p.name}]({p.name}) |")
            counts["decisions"] += 1
        if rows:
            block = (
                "| Decision ID | Title | Status | Gate | Updated | File |\n"
                "|---|---|---|---|---|---|\n" + "\n".join(rows)
            )
        else:
            block = "_No decisions recorded yet._"
        _replace_marker_block(dec_idx, "<!-- DECISIONS_INDEX_START -->", "<!-- DECISIONS_INDEX_END -->", block)

    return counts


def _replace_marker_block(path: Path, start_marker: str, end_marker: str, content: str) -> None:
    text = path.read_text(encoding="utf-8", errors="replace")
    s_idx = text.find(start_marker)
    e_idx = text.find(end_marker)
    if s_idx < 0 or e_idx < 0 or e_idx < s_idx:
        return
    new_text = text[: s_idx + len(start_marker)] + "\n" + content + "\n" + text[e_idx:]
    if new_text != text:
        tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        tmp.write_text(new_text, encoding="utf-8")
        os.replace(tmp, path)


def read_holographic_facts(facts_db: Path, report: dict[str, Any]) -> list[dict[str, str]]:
    """Read facts from memory_store.db read-only and filter through P3/secret gates."""
    if not facts_db.is_file():
        return []
    rows_out: list[dict[str, str]] = []
    con = sqlite3.connect(f"file:{facts_db}?mode=ro", uri=True, timeout=5)
    try:
        cur = con.cursor()
        for fid, content, cat, tags, updated_at in cur.execute(
            "SELECT fact_id, content, category, tags, updated_at FROM facts ORDER BY fact_id"
        ).fetchall():
            txt = str(content or "").strip()
            if not txt:
                continue
            if looks_p3(txt):
                report["blocked_p3"] += 1
                report["blocked_items"].append({"path": f"fact:{fid}", "reason": "p3"})
                continue
            if looks_secret(txt):
                report["blocked_secret"] += 1
                report["blocked_items"].append({"path": f"fact:{fid}", "reason": "secret"})
                continue
            title = f"Fact #{fid} [{cat or 'general'}]"
            body = f"{txt}\n\nCategory: {cat or 'general'} | Tags: {tags or '-'}"
            sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
            rows_out.append({
                "id": f"fact:{fid}",
                "source": "holographic_fact",
                "slug": f"fact-{fid}",
                "title": title,
                "origin_path": f"memory_store.db#fact_id={fid}",
                "gbrain_uri": f"fact://{fid}",
                "updated": str(updated_at or ""),
                "sha256": sha,
                "body": body,
            })
    finally:
        con.close()
    return rows_out


def write_fts5_index(index_db: Path, records: list[dict[str, str]]) -> None:
    """Atomically refresh the SQLite FTS5 mirror in WAL mode without breaking concurrent readers."""
    index_db.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(index_db), timeout=15)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("PRAGMA synchronous=NORMAL")
        con.execute("""
            CREATE TABLE IF NOT EXISTS pages (
                id TEXT PRIMARY KEY,
                source TEXT NOT NULL,
                slug TEXT NOT NULL,
                title TEXT NOT NULL,
                origin_path TEXT NOT NULL,
                gbrain_uri TEXT NOT NULL,
                updated TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                body TEXT NOT NULL
            )
        """)
        con.execute("""
            CREATE VIRTUAL TABLE IF NOT EXISTS pages_fts USING fts5(
                id UNINDEXED,
                source UNINDEXED,
                title,
                body,
                tokenize='unicode61'
            )
        """)
        con.execute("""
            CREATE TABLE IF NOT EXISTS index_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        with con:
            con.execute("DELETE FROM pages")
            con.execute("DELETE FROM pages_fts")
            con.executemany(
                "INSERT INTO pages (id, source, slug, title, origin_path, gbrain_uri, updated, sha256, body) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        r["id"], r["source"], r["slug"], r["title"],
                        r["origin_path"], r["gbrain_uri"], r["updated"], r["sha256"], r["body"]
                    )
                    for r in records
                ],
            )
            con.executemany(
                "INSERT INTO pages_fts (id, source, title, body) VALUES (?, ?, ?, ?)",
                [(r["id"], r["source"], r["title"], r["body"]) for r in records],
            )
            con.execute(
                "INSERT OR REPLACE INTO index_meta (key, value) VALUES ('last_built_utc', ?)",
                (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),),
            )
            con.execute(
                "INSERT OR REPLACE INTO index_meta (key, value) VALUES ('page_count', ?)",
                (str(len(records)),),
            )
    finally:
        con.close()


def run_ingest(
    *,
    paths: dict[str, Path] | None = None,
    mirror_brain: bool = False,
    sync_gbrain: bool = False,
    index_db: Path | None = None,
    rebuild_indexes: bool = True,
) -> dict[str, Any]:
    """Run deterministic $0-LLM ingestion across allowlisted sources."""
    p = paths or default_paths()
    report: dict[str, Any] = {
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "scanned": 0,
        "ingested_to_index": 0,
        "mirrored_written": 0,
        "mirrored_unchanged": 0,
        "mirrored_pruned": 0,
        "facts_indexed": 0,
        "blocked_p3": 0,
        "blocked_secret": 0,
        "blocked_excluded": 0,
        "blocked_oversize": 0,
        "blocked_items": [],
        "by_source": {},
        "gbrain_sync_ok": None,
        "gbrain_sync_output": "",
    }

    if rebuild_indexes and p["callosum_root"].is_dir():
        report["callosum_indexes"] = rebuild_callosum_indexes(p["callosum_root"])

    records: list[dict[str, str]] = []
    expected_mirrors: set[Path] = set()
    brain_dir = p["brain_dir"]

    for source, root, files in collect_sources(p):
        src_count = 0
        for fpath in files:
            report["scanned"] += 1
            excluded, reason = is_excluded_path(fpath, root=root)
            if excluded:
                report["blocked_excluded"] += 1
                report["blocked_items"].append({"path": str(fpath), "reason": reason})
                continue
            try:
                size = fpath.stat().st_size
            except OSError:
                continue
            if size > MAX_FILE_BYTES:
                report["blocked_oversize"] += 1
                report["blocked_items"].append({"path": str(fpath), "reason": f"oversize:{size}"})
                continue
            raw = fpath.read_text(encoding="utf-8-sig", errors="replace")
            if looks_p3(raw):
                report["blocked_p3"] += 1
                report["blocked_items"].append({"path": str(fpath), "reason": "p3"})
                continue
            if looks_secret(raw):
                report["blocked_secret"] += 1
                report["blocked_items"].append({"path": str(fpath), "reason": "secret"})
                continue

            meta, body = parse_frontmatter(raw)
            title = extract_title(fpath, meta, body)
            origin_rel = fpath.relative_to(root).as_posix()
            sha = hashlib.sha256(raw.encode("utf-8")).hexdigest()
            mtime = datetime.fromtimestamp(fpath.stat().st_mtime, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
            updated = str(meta.get("updated") or mtime)

            if looks_p3(f"{title}\n{origin_rel}"):
                report["blocked_p3"] += 1
                report["blocked_items"].append({"path": str(fpath), "reason": "p3_title_or_path"})
                continue
            if looks_secret(f"{title}\n{origin_rel}"):
                report["blocked_secret"] += 1
                report["blocked_items"].append({"path": str(fpath), "reason": "secret_title_or_path"})
                continue

            if source == "brain_native":
                brain_rel = origin_rel
                slug = brain_rel[:-3] if brain_rel.lower().endswith(".md") else brain_rel
            else:
                brain_rel = make_mirror_rel(source, root, fpath)
                slug = brain_rel[:-3]
            gbrain_uri = f"gbrain://page/{slug}"

            records.append({
                "id": f"{source}:{origin_rel}",
                "source": source,
                "slug": slug,
                "title": title,
                "origin_path": str(fpath),
                "gbrain_uri": gbrain_uri,
                "updated": updated,
                "sha256": sha,
                "body": body if body.strip() else raw,
            })
            src_count += 1

            if mirror_brain and source != "brain_native" and brain_dir.is_dir():
                target = brain_dir / brain_rel
                expected_mirrors.add(target.resolve())
                formatted = format_brain_markdown(
                    doc_type=SOURCE_TYPE_MAP.get(source, "note"),
                    title=title,
                    source=source,
                    origin_rel=origin_rel,
                    sha256=sha,
                    gbrain_uri=gbrain_uri,
                    updated=updated,
                    body=body if body.strip() else raw,
                )
                target.parent.mkdir(parents=True, exist_ok=True)
                if target.is_file():
                    existing = target.read_text(encoding="utf-8", errors="replace")
                    if existing == formatted:
                        report["mirrored_unchanged"] += 1
                        continue
                tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
                tmp.write_text(formatted, encoding="utf-8")
                os.replace(tmp, target)
                report["mirrored_written"] += 1

        report["by_source"][source] = src_count

    if mirror_brain and brain_dir.is_dir():
        for sub in MANAGED_BRAIN_SUBDIRS:
            sub_dir = brain_dir / sub
            if not sub_dir.is_dir():
                continue
            for existing_md in sub_dir.rglob("*.md"):
                if existing_md.resolve() not in expected_mirrors:
                    existing_md.unlink()
                    report["mirrored_pruned"] += 1

    facts = read_holographic_facts(p["facts_db"], report)
    report["facts_indexed"] = len(facts)
    all_records = records + facts
    report["ingested_to_index"] = len(all_records)

    target_db = index_db or p["index_db"]
    write_fts5_index(target_db, all_records)
    report["index_db"] = str(target_db)

    if sync_gbrain:
        exe = p["gbrain_exe"]
        if exe.is_file():
            env = dict(os.environ)
            env["GBRAIN_HOME"] = str(p["gbrain_home"])
            cmd = [str(exe), "sync", "--no-pull"]
            if os.name == "nt":
                cmd = [str(exe), "sync", "--source", "brain", "--no-pull"]
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=180,
                    env=env,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
                report["gbrain_sync_ok"] = proc.returncode == 0
                report["gbrain_sync_output"] = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[-1200:]
            except Exception as exc:
                report["gbrain_sync_ok"] = False
                report["gbrain_sync_output"] = str(exc)
        else:
            report["gbrain_sync_ok"] = False
            report["gbrain_sync_output"] = f"missing gbrain binary: {exe}"

    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mirror-brain", action="store_true", help="Mirror allowlisted Markdown into brain/")
    parser.add_argument("--sync-gbrain", action="store_true", help="Run gbrain sync after mirroring")
    parser.add_argument("--index-db", type=Path, default=None, help="Output SQLite FTS5 index path")
    parser.add_argument("--report", type=Path, default=None, help="Optional JSON report output path")
    args = parser.parse_args(argv)

    rep = run_ingest(
        mirror_brain=args.mirror_brain,
        sync_gbrain=args.sync_gbrain,
        index_db=args.index_db,
    )
    out = json.dumps(rep, indent=2, ensure_ascii=False)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(out + "\n", encoding="utf-8")
    print(out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
