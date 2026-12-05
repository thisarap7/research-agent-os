"""Read-only §4 Governance, Privacy, and Windows<->Mint Parity Audit for Banda OS Memory."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sqlite3
import subprocess
from typing import Any
import urllib.request

from banda_memory import default_memory_paths, list_decisions
from handoff_dispatch import looks_p3, looks_secret


def audit_memory(
    *,
    paths: dict[str, Path] | None = None,
    check_mint: bool = True,
) -> dict[str, Any]:
    """Audit local memory stores for Thinking/, P3, secrets, Decisions lock, and Mint parity."""
    p = paths or default_memory_paths()
    violations: list[dict[str, str]] = []

    # 1. Check FTS5 memory_index.sqlite3
    index_stats: dict[str, Any] = {"exists": p["index_db"].is_file(), "rows": 0}
    if p["index_db"].is_file():
        con = sqlite3.connect(f"file:{p['index_db']}?mode=ro", uri=True, timeout=5)
        try:
            rows = con.execute("SELECT id, origin_path, title, body FROM pages").fetchall()
            index_stats["rows"] = len(rows)
            for pid, origin_path, title, body in rows:
                low_origin = str(origin_path).lower()
                if "/thinking/" in low_origin.replace("\\", "/") or "\\thinking\\" in low_origin:
                    violations.append({"store": "index_db", "id": pid, "reason": "thinking_excluded"})
                if looks_p3(str(title)) or looks_p3(str(body)):
                    violations.append({"store": "index_db", "id": pid, "reason": "p3_leak"})
                if looks_secret(str(title)) or looks_secret(str(body)):
                    violations.append({"store": "index_db", "id": pid, "reason": "secret_leak"})
        finally:
            con.close()

    # 2. Check mirrored brain/ repo
    brain_stats: dict[str, Any] = {"exists": p["brain"].is_dir(), "md_files": 0, "git_head": None, "git_dirty": None}
    if p["brain"].is_dir():
        for md in p["brain"].rglob("*.md"):
            if ".git" in md.parts:
                continue
            brain_stats["md_files"] += 1
            if any(seg.lower() == "thinking" for seg in md.parts):
                violations.append({"store": "brain", "id": str(md), "reason": "thinking_excluded"})
            txt = md.read_text(encoding="utf-8", errors="replace")
            if looks_p3(txt):
                violations.append({"store": "brain", "id": str(md), "reason": "p3_leak"})
            if looks_secret(txt):
                violations.append({"store": "brain", "id": str(md), "reason": "secret_leak"})
        try:
            head = subprocess.run(
                ["git", "-C", str(p["brain"]), "rev-parse", "--short", "HEAD"],
                capture_output=True, text=True, timeout=5,
            )
            if head.returncode == 0:
                brain_stats["git_head"] = head.stdout.strip()
            st = subprocess.run(
                ["git", "-C", str(p["brain"]), "status", "--porcelain"],
                capture_output=True, text=True, timeout=5,
            )
            if st.returncode == 0:
                brain_stats["git_dirty"] = len([ln for ln in st.stdout.splitlines() if ln.strip()])
        except Exception:
            pass

    # 3. Check Callosum Agent_Briefs & Decisions
    callosum_stats: dict[str, Any] = {"decisions_total": 0, "decisions_approved": 0, "decisions_proposed": 0}
    decisions = list_decisions(p["callosum"])
    callosum_stats["decisions_total"] = len(decisions)
    for d in decisions:
        st = str(d.get("status") or "").lower()
        if st == "approved":
            callosum_stats["decisions_approved"] += 1
        else:
            callosum_stats["decisions_proposed"] += 1

    for sub in ("Agent_Briefs", "Decisions"):
        dpath = p["callosum"] / sub
        if dpath.is_dir():
            for md in dpath.glob("*.md"):
                txt = md.read_text(encoding="utf-8", errors="replace")
                if looks_p3(txt):
                    violations.append({"store": f"callosum/{sub}", "id": md.name, "reason": "p3_leak"})
                if looks_secret(txt):
                    violations.append({"store": f"callosum/{sub}", "id": md.name, "reason": "secret_leak"})

    # 4. Verify twin_gate.py presence on Windows
    win_gate = Path.home() / "AppData" / "Local" / "hermes" / "scripts" / "twin_gate.py"
    gate_stats: dict[str, Any] = {"windows_twin_gate": win_gate.is_file(), "mint_twin_gate": None}

    # 5. Optional read-only worker parity + health check (configured via env vars)
    mint_stats: dict[str, Any] = {"checked": check_mint}
    if check_mint:
        from ssh_config import resolve_ssh_executable, resolve_worker_health_url

        health_url = resolve_worker_health_url()
        if health_url:
            try:
                opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
                with opener.open(health_url, timeout=6) as r:
                    mint_stats["worker_healthz"] = json.loads(r.read().decode("utf-8"))
            except Exception as exc:
                mint_stats["worker_healthz_error"] = str(exc)
        else:
            mint_stats["worker_healthz_skipped"] = "AGENT_OS_WORKER_HEALTH_URL not set"

        ssh_target = os.environ.get("AGENT_OS_SSH_TARGET", "").strip()
        key_override = os.environ.get("AGENT_OS_SSH_KEY", "").strip()
        key = Path(key_override).expanduser() if key_override else (Path.home() / ".ssh" / "id_ed25519_worker")
        if ssh_target and key.is_file():
            try:
                cmd = [
                    resolve_ssh_executable(), "-i", str(key), "-o", "BatchMode=yes",
                    "-o", "ConnectTimeout=5", "-o", "StrictHostKeyChecking=yes",
                    ssh_target,
                    "git -C ~/brain rev-parse --short HEAD; ls -1 ~/brain | wc -l; "
                    "test -f ~/.hermes/scripts/twin_gate.py && echo gate_ok || echo gate_missing; "
                    "ls -1 ~/callosum/Agent_Briefs ~/callosum/Decisions 2>/dev/null | wc -l",
                ]
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=12)
                if res.returncode == 0:
                    lines = [ln.strip() for ln in res.stdout.splitlines() if ln.strip()]
                    mint_stats["ssh_ok"] = True
                    mint_stats["mint_brain_head"] = lines[0] if len(lines) > 0 else None
                    gate_stats["mint_twin_gate"] = (lines[2] == "gate_ok") if len(lines) > 2 else None
                    mint_stats["callosum_synced_items"] = int(lines[3]) if len(lines) > 3 and lines[3].isdigit() else None
                else:
                    mint_stats["ssh_ok"] = False
            except Exception as exc:
                mint_stats["ssh_ok"] = False
                mint_stats["ssh_error"] = str(exc)
        else:
            mint_stats["ssh_skipped"] = "AGENT_OS_SSH_TARGET or SSH key not configured"

    return {
        "ok": len(violations) == 0,
        "violation_count": len(violations),
        "violations": violations,
        "index": index_stats,
        "brain": brain_stats,
        "callosum": callosum_stats,
        "twin_gate": gate_stats,
        "mint": mint_stats,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-mint", action="store_true", help="Skip live Mint SSH/HTTP parity checks")
    args = parser.parse_args(argv)
    rep = audit_memory(check_mint=not args.no_mint)
    print(json.dumps(rep, indent=2))
    return 0 if rep["ok"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
