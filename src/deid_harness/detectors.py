"""Deterministic identifier detectors (Sri Lanka oriented). Recall > precision."""
from __future__ import annotations
import re
from typing import Callable, Iterable

# (kind, compiled regex)
PATTERNS: list[tuple[str, re.Pattern]] = [
    ("EMAIL", re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")),
    ("BHT", re.compile(r"\bB\.?H\.?T\.?[\s:#.\-]*(?:no\.?|number)?[\s:#.\-]*\d+(?:\s?[/\\\-]\s?\d+)?", re.I)),
    ("NIC", re.compile(r"\b\d{9}[VvXx]\b|\b\d{12}\b")),
    # mobile 07x / +947x / 00947x ; landline 0XX-XXXXXXX
    ("PHONE", re.compile(r"(?<!\d)(?:\+94|0094|0)?[\s-]?7\d[\s-]?\d{3}[\s-]?\d{4}(?!\d)|(?<!\d)0\d{2}[\s-]?\d{7}(?!\d)")),
]

# Bare BHT number in any spacing/separator: 1234/26, 1234 / 26, 1234-26, 1234\\26, 1234/2026. Only ever used to LOOK UP
# numbers already in the vault (never to mint new tokens), so dates like 2026-10-12 are left alone.
BHT_FLEX = re.compile(r"(?<![\d/\\\-])(\d{2,6})\s*[/\\\-]\s*((?:20)?\d{2})(?!\d)")
_BHT_NUM = re.compile(r"(\d+)\s*[/\\\-]\s*(\d+)")


def canon_bht(s: str) -> str | None:
    """Canonical key so every written form of one BHT maps to ONE code: '<number>/<yy>'."""
    m = _BHT_NUM.search(s)
    return f"{m.group(1)}/{m.group(2)[-2:]}" if m else None


# Extra detector hook, e.g. a local NER (Ollama/Presidio) returning (kind, text) spans.
ExtraDetector = Callable[[str], Iterable[tuple[str, str]]]


def regex_hits(text: str) -> list[tuple[str, str, int, int]]:
    out = []
    for kind, pat in PATTERNS:
        for m in pat.finditer(text):
            out.append((kind, m.group(0), m.start(), m.end()))
    return out
