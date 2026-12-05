"""Offline re-identification of a FINISHED tokenised analysis. Run by the human/app, never by the agent.
    python -m deid_harness.rehydrate analysis.tokenised.md --vault vault.db [--out analysis.md] [--sink results.db --record-id S001]
Reports tokens it could not resolve (e.g. an invented token) instead of silently passing them through.
"""
from __future__ import annotations
import argparse, re, sqlite3, sys
from .harness import TOKEN
from .vault import Vault


def rehydrate_strict(text: str, vault: Vault) -> tuple[str, list[str]]:
    unknown: list[str] = []

    def sub(m):
        v = vault.value_for(m.group(0))
        if v is None: unknown.append(m.group(0))
        return v if v is not None else m.group(0)
    return TOKEN.sub(sub, text), unknown


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("tokenised"); ap.add_argument("--vault", required=True)
    ap.add_argument("--out"); ap.add_argument("--sink"); ap.add_argument("--record-id", default="analysis")
    a = ap.parse_args()
    # Human-only guard: refuse when run by an agent/tool/pipe (no terminal). A speed bump, not a security boundary.
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("REFUSED: re-identification must be run by a person in an interactive terminal "
              "(not by an agent, script or pipe).", file=sys.stderr)
        sys.exit(4)
    if not (a.out or a.sink):
        print("REFUSED: give --out or --sink; re-identified text is never printed to the console.", file=sys.stderr)
        sys.exit(4)
    text, unknown = rehydrate_strict(open(a.tokenised, encoding="utf-8").read(), Vault(a.vault))
    if unknown:
        print(f"WARNING: {len(set(unknown))} unresolved token(s): {sorted(set(unknown))}", file=sys.stderr)
    if a.out: open(a.out, "w", encoding="utf-8").write(text)
    if a.sink:
        db = sqlite3.connect(a.sink)
        db.execute("CREATE TABLE IF NOT EXISTS results(record_id TEXT PRIMARY KEY, analysis TEXT)")
        db.execute("INSERT OR REPLACE INTO results VALUES(?,?)", (a.record_id, text)); db.commit()
    print(f"ok: re-identified {len(TOKEN.findall(open(a.tokenised, encoding='utf-8').read()))} token(s)"
          + (f"; {len(set(unknown))} unresolved" if unknown else ""))
    sys.exit(2 if unknown else 0)
