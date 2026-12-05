"""Unified zero-lock Banda OS memory bridge (Windows + Mint BANDA).

Provides:
- Concurrent read-only SQLite FTS5 search across compiled Markdown + holographic facts
- Safe confined page/fact retrieval (`gbrain://page/...`, `fact://...`, `callosum:...`, `notes:...`)
- Callosum `Agent_Briefs/` and `Decisions/` frontmatter readers
- Pointer-only handoff schema builder (`build_pointer_handoff`)
- Antigravity pre-flight log-stripping pruner (`preflight_prune`)

Strictly stdlib-only. Fails closed on `Thinking/`, symlink escapes, P3, and secrets.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Iterable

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


DEFAULT_P3_REFUSAL = (
    "That looks like patient-identifiable data (BHT/NIC/MRN), so I will not "
    "process or search it in BANDA OS memory."
)

VALID_PLATFORMS = frozenset({"windows", "mint", "any"})
VALID_GATES = frozenset({"L0", "L1", "L2", "L3"})


def default_memory_paths() -> dict[str, Path]:
    """Return host-appropriate default paths for index_db, facts_db, callosum, notes, brain."""
    home = Path.home()
    if os.name == "nt":
        hermes_home = Path(os.environ.get("HERMES_HOME") or (home / "AppData" / "Local" / "hermes"))
        return {
            "index_db": Path(
                os.environ.get("BANDA_MEMORY_INDEX_DB")
                or (hermes_home / "integrations" / "agent-handoff" / "memory_index.sqlite3")
            ),
            "facts_db": hermes_home / "memory_store.db",
            "callosum": Path(os.environ.get("BANDA_CALLOSUM_DIR") or (home / "OneDrive" / "callosum")),
            "notes": home / "Obsidian" / "notes",
            "brain": home / "brain",
            "logs_dir": hermes_home / "integrations" / "agent-handoff" / "bus" / "staging" / "logs",
        }
    hermes_home = Path(os.environ.get("HERMES_HOME") or (home / ".hermes"))
    return {
        "index_db": Path(
            os.environ.get("BANDA_MEMORY_INDEX_DB")
            or (hermes_home / "data" / "banda_memory_index.sqlite3")
        ),
        "facts_db": hermes_home / "memory_store.db",
        "callosum": Path(os.environ.get("BANDA_CALLOSUM_DIR") or (home / "callosum")),
        "notes": home / "Obsidian" / "notes",
        "brain": home / "brain",
        "logs_dir": hermes_home / "data" / "pruned_logs",
    }


def _parse_frontmatter(text: str) -> tuple[dict[str, Any], str]:
    norm = (text or "").lstrip("\ufeff").replace("\r\n", "\n")
    if not norm.startswith("---\n"):
        return {}, norm
    end = norm.find("\n---\n", 4)
    if end < 0:
        if norm.endswith("\n---"):
            end = len(norm) - 4
            body = ""
        else:
            return {}, norm
    else:
        body = norm[end + 5:]
    meta: dict[str, Any] = {}
    cur_list: str | None = None
    for line in norm[4:end].splitlines():
        if not line.strip() or line.strip().startswith("#"):
            continue
        if cur_list and re.match(r"^\s+-\s+", line):
            val = re.sub(r"^\s+-\s+", "", line).strip().strip("\"'")
            if isinstance(meta.get(cur_list), list):
                meta[cur_list].append(val)
            continue
        cur_list = None
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        key = k.strip()
        val = v.strip()
        if not val:
            meta[key] = []
            cur_list = key
        elif val == "[]":
            meta[key] = []
        elif val.startswith("[") and val.endswith("]"):
            inner = val[1:-1].strip()
            meta[key] = [x.strip().strip("\"'") for x in inner.split(",") if x.strip()] if inner else []
        else:
            meta[key] = val.strip("\"'")
    return meta, body.lstrip("\n")


def _build_fts_query(raw: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_]+", raw or "")
    if not tokens:
        return ""
    return " AND ".join(f'"{t}"' for t in tokens[:10])


def _safe_snippet(text: str, needle: str, width: int = 240) -> str:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return ""
    low = clean.casefold()
    terms = [t.casefold() for t in re.findall(r"[A-Za-z0-9_]+", needle or "") if len(t) >= 2]
    pos = -1
    for t in terms:
        idx = low.find(t)
        if idx >= 0:
            pos = idx
            break
    if pos < 0:
        return clean[:width] + ("..." if len(clean) > width else "")
    start = max(0, pos - 60)
    end = min(len(clean), start + width)
    prefix = "..." if start > 0 else ""
    suffix = "..." if end < len(clean) else ""
    return prefix + clean[start:end].strip() + suffix


def search_memory(
    query: str,
    index_db: Path | None = None,
    *,
    sources: Iterable[str] | None = None,
    limit: int = 8,
) -> dict[str, Any]:
    """Search the zero-lock SQLite FTS5 memory mirror. Fails closed on P3 or secrets."""
    q = (query or "").strip()
    if not q:
        return {"ok": False, "error": "empty_query", "query": "", "count": 0, "results": []}
    if looks_p3(q):
        return {"ok": False, "error": "p3_refused", "message": DEFAULT_P3_REFUSAL, "count": 0, "results": []}
    if looks_secret(q):
        return {"ok": False, "error": "secret_refused", "count": 0, "results": []}

    db_path = Path(index_db) if index_db else default_memory_paths()["index_db"]
    if not db_path.is_file():
        return {"ok": False, "error": "index_missing", "index_db": str(db_path), "count": 0, "results": []}

    lim = max(1, min(int(limit), 25))
    src_list = [s.strip() for s in (sources or []) if s and s.strip()]
    fts_q = _build_fts_query(q)
    rows: list[tuple[Any, ...]] = []

    con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    try:
        where_src = ""
        params: list[Any] = []
        if src_list:
            placeholders = ",".join("?" for _ in src_list)
            where_src = f" AND p.source IN ({placeholders})"
            params.extend(src_list)

        if fts_q:
            try:
                sql = (
                    "SELECT p.id, p.source, p.slug, p.title, p.origin_path, p.gbrain_uri, p.updated, p.body, "
                    "bm25(pages_fts) AS rank "
                    "FROM pages_fts JOIN pages p ON p.id = pages_fts.id "
                    f"WHERE pages_fts MATCH ?{where_src} "
                    "ORDER BY rank LIMIT ?"
                )
                rows = con.execute(sql, [fts_q, *params, lim * 2]).fetchall()
            except sqlite3.OperationalError:
                rows = []

        if not rows:
            # Graceful LIKE fallback for substring/punctuation queries
            like = f"%{q}%"
            sql_like = (
                "SELECT p.id, p.source, p.slug, p.title, p.origin_path, p.gbrain_uri, p.updated, p.body, 0.0 AS rank "
                "FROM pages p "
                f"WHERE (p.title LIKE ? OR p.body LIKE ?){where_src} "
                "ORDER BY p.updated DESC LIMIT ?"
            )
            rows = con.execute(sql_like, [like, like, *params, lim * 2]).fetchall()
    finally:
        con.close()

    results: list[dict[str, Any]] = []
    for pid, src, slug, title, origin_path, gbrain_uri, updated, body, rank in rows:
        if "thinking" in Path(str(origin_path)).parts or "Thinking" in Path(str(origin_path)).parts:
            continue
        snip = _safe_snippet(str(body or ""), q)
        if looks_p3(title) or looks_p3(snip) or looks_secret(title) or looks_secret(snip):
            continue
        results.append({
            "id": pid,
            "source": src,
            "slug": slug,
            "title": title,
            "path": origin_path,
            "gbrain_uri": gbrain_uri,
            "updated": updated,
            "score": round(-float(rank), 4) if rank else 0.0,
            "snippet": snip,
        })
        if len(results) >= lim:
            break

    return {
        "ok": True,
        "query": q,
        "count": len(results),
        "results": results,
    }


def _confine_path(root: Path, rel: str) -> Path:
    """Resolve rel strictly inside root and reject Thinking/ and symlinks."""
    root_res = root.resolve(strict=True)
    cleaned = (rel or "").replace("\\", "/").lstrip("/")
    if not cleaned:
        raise ValueError("empty_relative_path")
    cand = (root_res / cleaned)
    if cand.is_symlink():
        raise PermissionError("symlink_refused")
    resolved = cand.resolve(strict=True)
    if not resolved.is_relative_to(root_res):
        raise PermissionError("path_traversal_refused")
    for part in resolved.relative_to(root_res).parts:
        low = part.lower()
        if low == "thinking" or low.startswith("."):
            raise PermissionError(f"excluded_segment:{part}")
    return resolved


def get_memory_page(
    ref: str,
    *,
    index_db: Path | None = None,
    roots: dict[str, Path] | None = None,
    max_chars: int = 8000,
) -> dict[str, Any]:
    """Retrieve a single compiled page, fact, or confined vault file safely."""
    raw_ref = (ref or "").strip()
    if not raw_ref:
        return {"ok": False, "error": "empty_ref"}
    if looks_p3(raw_ref) or looks_secret(raw_ref):
        return {"ok": False, "error": "p3_or_secret_refused"}

    paths = roots or default_memory_paths()
    db_path = Path(index_db) if index_db else paths["index_db"]
    cap = max(200, min(int(max_chars), 30000))

    # 1. Try index lookup by exact id, gbrain_uri, or slug
    lookup_id = raw_ref
    if raw_ref.startswith("fact:") and not raw_ref.startswith("fact://"):
        lookup_id = raw_ref
    if db_path.is_file():
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "SELECT id, source, slug, title, origin_path, gbrain_uri, updated, body FROM pages "
                "WHERE id = ? OR gbrain_uri = ? OR slug = ? LIMIT 1",
                (lookup_id, raw_ref, raw_ref.removeprefix("gbrain://page/")),
            ).fetchone()
        finally:
            con.close()
        if row:
            pid, src, slug, title, origin_path, gbrain_uri, updated, body = row
            if looks_p3(body) or looks_secret(body):
                return {"ok": False, "error": "p3_or_secret_refused"}
            text = str(body or "")
            return {
                "ok": True,
                "id": pid,
                "source": src,
                "slug": slug,
                "title": title,
                "path": origin_path,
                "gbrain_uri": gbrain_uri,
                "updated": updated,
                "truncated": len(text) > cap,
                "content": text[:cap],
            }

    # 2. Direct confined vault lookup: callosum:<rel>, notes:<rel>, brain:<rel>
    for prefix, root_key in (("callosum:", "callosum"), ("notes:", "notes"), ("brain:", "brain")):
        if raw_ref.startswith(prefix):
            root = paths.get(root_key)
            if not root or not Path(root).is_dir():
                return {"ok": False, "error": f"missing_root:{root_key}"}
            try:
                target = _confine_path(Path(root), raw_ref[len(prefix):])
            except (ValueError, FileNotFoundError, PermissionError) as exc:
                return {"ok": False, "error": str(exc)}
            text = target.read_text(encoding="utf-8-sig", errors="replace")
            if looks_p3(text) or looks_secret(text):
                return {"ok": False, "error": "p3_or_secret_refused"}
            return {
                "ok": True,
                "id": raw_ref,
                "source": root_key,
                "title": target.stem,
                "path": str(target),
                "truncated": len(text) > cap,
                "content": text[:cap],
            }

    return {"ok": False, "error": "not_found", "ref": raw_ref}


def _scan_callosum_dir(folder: Path, id_key: str) -> list[dict[str, Any]]:
    if not folder.is_dir():
        return []
    items: list[dict[str, Any]] = []
    for p in sorted(folder.glob("*.md")):
        if p.name in ("_template.md", "index.md") or p.is_symlink():
            continue
        raw = p.read_text(encoding="utf-8-sig", errors="replace")
        if looks_p3(raw) or looks_secret(raw):
            continue
        meta, body = _parse_frontmatter(raw)
        title = str(meta.get("title") or "").strip()
        if not title:
            for ln in body.splitlines():
                if ln.strip().startswith("# "):
                    title = ln.strip()[2:].strip()
                    break
        items.append({
            id_key: meta.get(id_key) or p.stem,
            "title": title or p.stem,
            "status": meta.get("status") or ("proposed" if id_key == "decision_id" else "open"),
            "project": meta.get("project") or "",
            "owner_agent": meta.get("owner_agent") or meta.get("proposer") or "",
            "platform_lock": meta.get("platform_lock") or "any",
            "gate_level": meta.get("gate_level") or "L1",
            "gbrain_refs": meta.get("gbrain_refs") or [],
            "codegraph_entry": meta.get("codegraph_entry") or "",
            "updated": meta.get("updated") or "",
            "file": p.name,
            "path": str(p),
        })
    return items


def list_briefs(callosum_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return all P3-safe job briefs from callosum/Agent_Briefs/."""
    base = Path(callosum_dir) if callosum_dir else default_memory_paths()["callosum"]
    return _scan_callosum_dir(base / "Agent_Briefs", "job_id")


def list_decisions(callosum_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return all P3-safe architectural decisions from callosum/Decisions/."""
    base = Path(callosum_dir) if callosum_dir else default_memory_paths()["callosum"]
    return _scan_callosum_dir(base / "Decisions", "decision_id")


def build_pointer_handoff(
    job_id: str,
    from_agent: str,
    to_agent: str,
    brief_note: str,
    *,
    platform_lock: str = "windows",
    gbrain_refs: list[str] | None = None,
    codegraph_entry: str = "",
    gate_level: str = "L1",
    summary: str = "",
) -> dict[str, Any]:
    """Validate and construct a pointer-only handoff payload (no prose/log dumps)."""
    jid = (job_id or "").strip()
    frm = (from_agent or "").strip().lower()
    to = (to_agent or "").strip().lower()
    brief = (brief_note or "").strip().replace("\\", "/")
    plat = (platform_lock or "windows").strip().lower()
    gate = (gate_level or "L1").strip().upper()
    refs = [str(r).strip() for r in (gbrain_refs or []) if str(r).strip()]
    cg = (codegraph_entry or "").strip()
    summ = (summary or "").strip()

    if not jid or not frm or not to or not brief:
        raise ValueError("job_id, from_agent, to_agent, and brief_note are required")
    if plat not in VALID_PLATFORMS:
        raise ValueError(f"invalid platform_lock: {plat}")
    if gate not in VALID_GATES:
        raise ValueError(f"invalid gate_level: {gate}")
    if len(summ) > 400:
        raise ValueError("pointer handoff summary exceeds 400 chars; keep details in brief_note")

    joined = f"{jid}\n{brief}\n{cg}\n{summ}\n" + "\n".join(refs)
    if looks_p3(joined):
        raise ValueError("p3_refused: pointer handoff cannot contain patient identifiers")
    if looks_secret(joined):
        raise ValueError("secret_refused: pointer handoff cannot contain credentials")

    payload: dict[str, Any] = {
        "job_id": jid,
        "from_agent": frm,
        "to_agent": to,
        "platform_lock": plat,
        "brief_note": brief,
        "gbrain_refs": refs,
        "codegraph_entry": cg,
        "gate_level": gate,
    }
    if summ:
        payload["summary"] = summ
    return payload


def preflight_prune(
    text: str,
    *,
    log_dir: Path | None = None,
    job_id: str = "JOB",
    max_inline_lines: int = 40,
    max_inline_chars: int = 3000,
) -> dict[str, Any]:
    """Strip oversized raw logs into log_dir and return a compact pointer-augmented brief."""
    raw = (text or "").replace("\r\n", "\n")
    orig_len = len(raw)
    lines = raw.splitlines()
    if orig_len <= max_inline_chars and len(lines) <= max_inline_lines:
        return {
            "pruned": False,
            "text": raw,
            "log_path": None,
            "original_chars": orig_len,
            "final_chars": orig_len,
            "bytes_saved": 0,
        }

    target_dir = Path(log_dir) if log_dir else default_memory_paths()["logs_dir"]
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_id = re.sub(r"[^A-Za-z0-9_.-]+", "-", (job_id or "JOB").strip())[:48] or "JOB"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    log_path = target_dir / f"{safe_id}-{stamp}.log"
    if not looks_p3(raw) and not looks_secret(raw):
        log_path.write_text(raw, encoding="utf-8")
        log_ref = str(log_path)
    else:
        log_path.write_text("[redacted: P3/secret pattern detected in raw log]\n", encoding="utf-8")
        log_ref = f"{log_path} (redacted)"

    head = lines[:15]
    tail = lines[-10:] if len(lines) > 25 else []
    compact_lines = head + [f"... [{max(0, len(lines) - len(head) - len(tail))} lines moved to {log_ref}] ..."] + tail
    compact = "\n".join(compact_lines)
    if len(compact) > max_inline_chars:
        compact = compact[: max_inline_chars - 80] + f"\n... [truncated; full log: {log_ref}]"

    return {
        "pruned": True,
        "text": compact,
        "log_path": str(log_path),
        "original_chars": orig_len,
        "final_chars": len(compact),
        "bytes_saved": max(0, orig_len - len(compact)),
    }


def format_search_reply(res: dict[str, Any], *, voice: bool = False, max_chars: int = 2000) -> str:
    """Format search_memory output cleanly for BANDA voice (short) or typed chat."""
    if not res.get("ok"):
        if res.get("error") == "p3_refused":
            return DEFAULT_P3_REFUSAL
        if res.get("error") == "index_missing":
            return "The local memory index is not built yet."
        return "Memory search could not run."
    items = res.get("results") or []
    if not items:
        return f"Nothing found in memory for {res.get('query', '')}."
    if voice:
        parts = []
        for item in items[:3]:
            snip = re.sub(r"https?://\S+", "", str(item.get("snippet") or "")).strip()
            parts.append(f"{item['title']}: {snip[:110]}")
        out = " ".join(parts)
        return out[:480]
    lines = [f"Found {len(items)} memory match(es) for `{res.get('query', '')}`:"]
    for i, item in enumerate(items[:6], 1):
        lines.append(f"{i}. **{item['title']}** (`{item['source']}`, `{item['gbrain_uri']}`) — {item['snippet']}")
    joined = "\n".join(lines)
    return joined[:max_chars]
