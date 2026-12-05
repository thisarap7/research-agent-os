"""Recall/over-redaction evaluation on SYNTHETIC notes. Worst case: no per-record known identifiers.
Leak-based recall: a gold identifier counts as caught only if it no longer appears in scrubbed text.
    python -m deid_harness.eval [--ollama] [--n 300]
"""
from __future__ import annotations
import argparse, math, tempfile, os
from collections import defaultdict
from .ner import combined_detector
from .pseudonymise import scrub_text
from .synth import make
from .vault import Vault, new_key


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0: return (0.0, 0.0)
    p = k / n; d = 1 + z * z / n
    c = (p + z * z / (2 * n)) / d; h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (c - h, c + h)


def evaluate(n: int = 300, use_ollama: bool = False, seed: int = 7) -> dict:
    det = combined_detector(use_ollama)
    with tempfile.TemporaryDirectory() as d, Vault(os.path.join(d, "v.db"), new_key()) as vault:
        caught, total = defaultdict(int), defaultdict(int)
        keep_ok = keep_tot = 0
        for ex in make(n, seed):
            out = scrub_text(ex["text"], vault, [], det)
            for kind, g in ex["gold"]:
                total[kind] += 1
                caught[kind] += g.casefold() not in out.casefold()
            for k in ex["keep"]:
                if k in ex["text"]:                      # only phrases actually present in the input
                    keep_tot += 1; keep_ok += k in out
    res = {k: (caught[k], total[k], *wilson(caught[k], total[k])) for k in total}
    res["_clinical_preserved"] = (keep_ok, keep_tot, *wilson(keep_ok, keep_tot))
    return res


if __name__ == "__main__":
    ap = argparse.ArgumentParser(); ap.add_argument("--ollama", action="store_true"); ap.add_argument("--n", type=int, default=300)
    a = ap.parse_args()
    print(f"{'class':22}{'caught/total':>14}{'recall':>9}   95% CI (Wilson)")
    for k, (c, t, lo, hi) in evaluate(a.n, a.ollama).items():
        print(f"{k:22}{f'{c}/{t}':>14}{c/t:>9.3f}   [{lo:.3f}, {hi:.3f}]")
