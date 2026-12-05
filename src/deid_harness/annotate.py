"""Annotation + recall scoring for the free-text cue layer. Run LOCALLY; real notes never go through Claude.

Clinician annotates by inline markup in a CSV (Excel/Notepad):  [[LABEL:text]] marks an identifier,  {{text}} marks a
clinical phrase that must survive (over-redaction check). Labels: PERSON ADDRESS PHONE NIC BHT EMAIL.
    python -m deid_harness.annotate init  --notes notes.csv --out to_annotate.csv --annotator A     (notes.csv: note_id,text)
    python -m deid_harness.annotate check to_annotate.csv                                           (validates; counts only)
    python -m deid_harness.annotate score annotated.csv [--min-lower 0.95] [--misses-out misses.jsonl]
Console output is COUNTS ONLY. Missed identifiers go only to --misses-out (a local file; treat as identifiable).
Scoring runs the cue layer alone with NO per-record known identifiers (worst case; the pipeline also scrubs the record's
own ID columns). Leak-based: an identifier counts as caught only if it no longer appears in the scrubbed text.
"""
from __future__ import annotations
import argparse, csv, json, os, re, sys, tempfile
from collections import defaultdict
from .eval import wilson
from .ner import combined_detector
from .pseudonymise import scrub_text
from .vault import Vault, new_key

LABELS = ("PERSON", "ADDRESS", "PHONE", "NIC", "BHT", "EMAIL")
SPAN = re.compile(r"\[\[([A-Z]+):(.+?)\]\]", re.S)
KEEP = re.compile(r"\{\{(.+?)\}\}", re.S)


class AnnotationError(ValueError):
    pass


def parse_marked(marked: str, note_id: str = "?") -> tuple[str, list[tuple[str, str]], list[str]]:
    """-> (clean text, [(label, text)], [keep phrases]). Errors name the note and problem, never quote the text."""
    gold = []
    for m in SPAN.finditer(marked):
        if m.group(1) not in LABELS:
            raise AnnotationError(f"note {note_id}: unknown label '{m.group(1)}' (allowed: {', '.join(LABELS)})")
        if "[[" in m.group(2) or "{{" in m.group(2):
            raise AnnotationError(f"note {note_id}: nested markup is not allowed")
        gold.append((m.group(1), m.group(2).strip()))
    keep = [k.strip() for k in KEEP.findall(SPAN.sub(lambda m: m.group(2), marked))]
    clean = KEEP.sub(lambda m: m.group(1), SPAN.sub(lambda m: m.group(2), marked))
    if "[[" in clean or "]]" in clean or "{{" in clean or "}}" in clean:
        raise AnnotationError(f"note {note_id}: unbalanced or malformed markup")
    if any(not t for _, t in gold):
        raise AnnotationError(f"note {note_id}: empty annotation")
    return clean, gold, keep


def _read(path: str) -> list[dict]:
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    for need in ("note_id", "text_marked"):
        if not rows or need not in rows[0]:
            raise AnnotationError(f"{path}: needs columns note_id, text_marked")
    return rows


def cmd_init(a) -> int:
    with open(a.notes, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if not rows or not {"note_id", "text"} <= set(rows[0]):
        print("error: notes CSV needs columns note_id,text", file=sys.stderr); return 1
    os.makedirs(os.path.dirname(a.out) or ".", exist_ok=True)
    with open(a.out, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f); w.writerow(["note_id", "annotator", "text_marked"])
        for r in rows: w.writerow([r["note_id"], a.annotator, r["text"]])
    print(f"ok: {len(rows)} notes -> {a.out} (open locally; mark identifiers as [[PERSON:name]]; see ANNOTATION_GUIDE.md)")
    return 0


def _summarise(rows) -> tuple[dict, int]:
    counts, bad = defaultdict(int), 0
    for r in rows:
        try:
            _, gold, _ = parse_marked(r["text_marked"], r["note_id"])
        except AnnotationError as e:
            print(f"ERROR {e}", file=sys.stderr); bad += 1; continue
        for k, _t in gold: counts[k] += 1
    return counts, bad


def cmd_check(a) -> int:
    rows = _read(a.annotated); counts, bad = _summarise(rows)
    print(f"{len(rows)} notes, {bad} with markup errors; spans: " + ", ".join(f"{k}={counts.get(k, 0)}" for k in LABELS))
    return 1 if bad else 0


def score(rows: list[dict], det=None, misses_out: str | None = None) -> dict:
    det = det or combined_detector()
    caught, total = defaultdict(int), defaultdict(int)
    keep_ok = keep_tot = leaky_notes = 0
    misses = []
    with tempfile.TemporaryDirectory() as d, Vault(os.path.join(d, "v.db"), new_key()) as vault:
        for r in rows:
            clean, gold, keep = parse_marked(r["text_marked"], r["note_id"])
            out = scrub_text(clean, vault, [], det)
            low, note_leak = out.casefold(), False
            for kind, g in gold:
                total[kind] += 1
                ok = g.casefold() not in low
                caught[kind] += ok
                if not ok:
                    note_leak = True; misses.append({"note_id": r["note_id"], "label": kind, "text": g})
            for k in keep:
                keep_tot += 1; keep_ok += k.casefold() in low
            leaky_notes += note_leak
    if misses_out:
        with open(misses_out, "w", encoding="utf-8") as f:
            for m in misses: f.write(json.dumps(m, ensure_ascii=False) + "\n")
    res = {k: (caught[k], total[k], *wilson(caught[k], total[k])) for k in LABELS if total[k]}
    res["_all_identifiers"] = (sum(caught.values()), sum(total.values()), *wilson(sum(caught.values()), sum(total.values())))
    res["_notes_with_no_leak"] = (len(rows) - leaky_notes, len(rows), *wilson(len(rows) - leaky_notes, len(rows)))
    if keep_tot:
        res["_clinical_preserved"] = (keep_ok, keep_tot, *wilson(keep_ok, keep_tot))
    return res


def cmd_score(a) -> int:
    rows = _read(a.annotated); counts, bad = _summarise(rows)
    if bad: print("fix markup errors first (run `check`)", file=sys.stderr); return 1
    res = score(rows, misses_out=a.misses_out)
    print(f"{'class':22}{'caught/total':>14}{'recall':>9}   95% CI (Wilson)   note")
    fail = False
    for k, (c, t, lo, hi) in res.items():
        flag = ""
        if not k.startswith("_clinical") and a.min_lower is not None:
            if t < 30: flag = "n<30: too few to certify"; fail = True
            elif lo < a.min_lower: flag = f"lower bound < {a.min_lower}"; fail = True
        print(f"{k:22}{f'{c}/{t}':>14}{c/t:>9.3f}   [{lo:.3f}, {hi:.3f}]   {flag}")
    if a.misses_out: print(f"missed identifiers written to {a.misses_out} (identifiable; keep local)")
    print("Scope: cue layer alone, no per-record known identifiers. Only as good as the annotation: report annotator "
          "count, note provenance and sampling alongside these numbers.")
    return 1 if fail else 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    i = sub.add_parser("init"); i.add_argument("--notes", required=True); i.add_argument("--out", required=True)
    i.add_argument("--annotator", default="A")
    c = sub.add_parser("check"); c.add_argument("annotated")
    s = sub.add_parser("score"); s.add_argument("annotated"); s.add_argument("--min-lower", type=float)
    s.add_argument("--misses-out")
    a = ap.parse_args()
    try:
        sys.exit({"init": cmd_init, "check": cmd_check, "score": cmd_score}[a.cmd](a))
    except AnnotationError as e:
        print(f"ERROR {e}", file=sys.stderr); sys.exit(1)
