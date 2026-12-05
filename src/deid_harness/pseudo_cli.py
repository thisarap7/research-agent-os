"""Pseudonymise / verify CLI - the reusable step behind the `deid-pseudonymise` skill.

    python -m deid_harness.pseudo_cli run    --csv cases.csv --policy policy.json --vault vault.db --out tokenised.jsonl
    python -m deid_harness.pseudo_cli run    --csv cases.csv --bht-only BHT --vault vault.db --out tokenised.jsonl   (BHT-only mode)
    python -m deid_harness.pseudo_cli verify tokenised.jsonl --vault vault.db

Reads raw data inside THIS process only and prints COUNTS ONLY (never values), so a calling agent never sees raw data.
There is deliberately no re-identify command here: use `python -m deid_harness.rehydrate` as a human step, offline.
Exit codes: 0 ok, 3 egress gate blocked (output file is NOT written), 1 other error.
"""
from __future__ import annotations
import argparse, json, os, sys
from .gate import EgressBlocked, check_payload
from .harness import read_csv
from .ner import combined_detector
from .policy import Policy, bht_only
from .pseudonymise import pseudonymise, prime_vault
from .vault import Vault


def cmd_run(a) -> int:
    recs = read_csv(a.csv)
    if bool(a.policy) == bool(a.bht_only):
        print("error: give exactly one of --policy or --bht-only <BHT column>", file=sys.stderr); return 1
    if a.bht_only:
        if not recs:
            print("error: empty CSV", file=sys.stderr); return 1
        if "record_id" not in recs[0]:                         # study key that is NOT the BHT
            for i, r in enumerate(recs, 1): r["record_id"] = f"R{i:04d}"
        try:
            pol = bht_only(list(recs[0]), a.bht_only)
        except ValueError as e:
            print(f"error: {e}", file=sys.stderr); return 1
    else:
        pol = Policy.load(a.policy)
    if not recs or pol.record_id not in recs[0]:
        print(f"error: CSV must have the policy record_id column '{pol.record_id}'", file=sys.stderr)
        return 1
    det = combined_detector()                                   # cue-layer NER only (Decision record)
    with Vault(a.vault) as vault:
        prime_vault(recs, pol, vault)
        out = [pseudonymise(r, pol, vault, det) for r in recs]
        try:
            check_payload(out, vault)                           # fail closed: write nothing on a hit
        except EgressBlocked as e:
            print(f"BLOCKED: {e}; no output written", file=sys.stderr)
            return 3
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", encoding="utf-8", newline="\n") as f:
        for r in out:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    dropped = sorted(set(recs[0]) - set(pol.columns) - {pol.record_id})
    print(f"ok: {len(out)} records -> {a.out}; unknown columns dropped: {len(dropped)}")
    return 0


def cmd_verify(a) -> int:
    with open(a.tokenised, encoding="utf-8") as f:
        rows = [json.loads(line) for line in f if line.strip()]
    with Vault(a.vault) as vault:
        try:
            check_payload(rows, vault)
        except EgressBlocked as e:
            print(f"FAIL: {e}", file=sys.stderr)
            return 3
    print(f"ok: {len(rows)} records pass the egress gate")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run"); r.add_argument("--csv", required=True); r.add_argument("--policy")
    r.add_argument("--bht-only", metavar="COLUMN", help="BHT is the only identifier; all other columns kept (scrubbed as text)")
    r.add_argument("--vault", required=True); r.add_argument("--out", required=True)
    v = sub.add_parser("verify"); v.add_argument("tokenised"); v.add_argument("--vault", required=True)
    a = ap.parse_args()
    sys.exit(cmd_run(a) if a.cmd == "run" else cmd_verify(a))
