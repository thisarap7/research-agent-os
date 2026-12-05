"""Local NER for free-text names / addresses. Nothing here may leave the machine.

Two layers, both run in `combined_detector`:
  1. cue_detector  - deterministic: titles, relation cues, 'informant:' cues, street addresses.
  2. ollama_detector - local LLM (loopback Ollama only) proposing spans; every span is verified
     to occur verbatim in the input before use. Fails CLOSED (raises) if Ollama is unreachable.
Neither is guaranteed complete: measure recall with `python -m deid_harness.eval`.
"""
from __future__ import annotations
import json, os, re, urllib.request
from urllib.parse import urlparse
from .detectors import ExtraDetector

CAP = r"[A-Z][a-zA-Z'\-]{1,}"
NAME = rf"{CAP}(?:\s+{CAP}){{0,3}}"
REL = (r"wife|husband|spouse|son|daughter|mother|father|brother|sister|relative|neighbou?r|friend|"
       r"guardian|caretaker|employer|colleague|teacher|informant|named|called|name is")
CUES: list[tuple[str, re.Pattern, int]] = [   # (kind, pattern, group)
    ("PERSON", re.compile(rf"\b(?:Mr|Mrs|Ms|Miss|Dr|Rev|Ven|Prof|Master|Baby)\.?\s+({NAME})"), 1),
    ("PERSON", re.compile(rf"\b(?:{REL})\b\s*(?:[,:\-]|is|of)?\s*(?:Mr|Mrs|Ms|Dr)?\.?\s*({NAME})", re.I), 1),
    ("PERSON", re.compile(rf"\b({NAME})\s*\(\s*(?:{REL})\s*\)", re.I), 1),
    ("PERSON", re.compile(rf"\b(?:contact|next of kin|nok|referred by|seen by|consultant|guardian|reported by)\s*[:\-]\s*({NAME})", re.I), 1),
    ("PERSON", re.compile(rf"(?:^|[.\n]\s*)({CAP}\s+{CAP}(?:\s+{CAP})?)\s+(?:presented|was|is|has|had|reports?|reported|developed|admitted|complains?|complained|denies|came|attended|arrived|developed)\b"), 1),
    ("ADDRESS", re.compile(r"\b(No\.?\s*\d+[A-Za-z]?(?:[/-]\d+)?,?\s+[A-Z][\w .'-]*?"
                           r"(?:Road|Rd|Lane|Mawatha|Street|St|Place|Avenue|Watte|Gardens|Terrace)\b(?:,\s*[A-Z][a-z]+)?)"), 1),
]
# capitalised words that are clinical, not names (lower-case compare)
STOP = {w.lower() for w in """Dengue Fever Hepatitis Malaria Leptospirosis Typhoid Influenza Covid Sepsis Shock Plasma
Leakage Hypotension Thrombocytopenia Day Critical Febrile Recovery Ward ICU Hospital Colombo Kandy Galle Jaffna
Monday Tuesday Wednesday Thursday Friday Saturday Sunday January February March April May June July August
September October November December Normal Stable Mild Severe Moderate Warning Signs Patient Doctor Nurse Consultant
Admitted Discharged Review Plan Advice Fluids Paracetamol Ringer Saline Platelets Haematocrit""".split()}


def _clean(s: str) -> str:
    return s.strip(" ,.:;-")


def cue_detector(text: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for kind, pat, g in CUES:
        for m in pat.finditer(text):
            span = _clean(m.group(g))
            words = span.split()
            while words and words[-1].lower() in STOP:      # trim trailing clinical words
                words.pop()
            span = " ".join(words)
            if len(span) >= 3 and span.lower() not in STOP:
                out.append((kind, span))
    return out


def _loopback(url: str) -> None:
    if urlparse(url).hostname not in ("127.0.0.1", "localhost", "::1"):
        raise RuntimeError(f"NER host must be loopback (P3 guard), got {url}")


NER_PROMPT = ("Extract every personal name (patients, relatives, staff, informants) and every street "
              "address from the clinical text. Do NOT extract diseases, drugs, hospitals, wards, districts "
              "or cities. Copy each span EXACTLY as written. Reply JSON only: "
              '{"entities":[{"kind":"PERSON|ADDRESS","text":"..."}]}')


def ollama_detector(model: str | None = None, url: str | None = None, timeout: int = 120) -> ExtraDetector:
    url = url or os.environ.get("DEID_NER_OLLAMA", "http://127.0.0.1:11434")
    _loopback(url)
    model = model or os.environ.get("DEID_NER_MODEL", "qwen3:4b-instruct-2507-q4_K_M")

    def detect(text: str) -> list[tuple[str, str]]:
        body = json.dumps({"model": model, "stream": False, "format": "json",
                           "options": {"temperature": 0},
                           "messages": [{"role": "system", "content": NER_PROMPT},
                                        {"role": "user", "content": text}]}).encode()
        req = urllib.request.Request(url + "/api/chat", data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                ents = json.loads(json.loads(r.read())["message"]["content"]).get("entities", [])
        except (OSError, ValueError, KeyError) as e:           # fail closed
            raise RuntimeError("local NER unavailable - refusing to continue without it") from e
        out = []
        for e in ents:
            t, k = _clean(str(e.get("text", ""))), e.get("kind")
            if k in ("PERSON", "ADDRESS") and len(t) >= 3 and t in text and t.lower() not in STOP:
                out.append((k, t))
        return out
    return detect


def combined_detector(use_ollama: bool = False, **kw) -> ExtraDetector:
    llm = ollama_detector(**kw) if use_ollama else None

    def detect(text: str) -> list[tuple[str, str]]:
        hits = cue_detector(text) + (llm(text) if llm else [])
        return sorted(set(hits), key=lambda h: -len(h[1]))     # longest first
    return detect
