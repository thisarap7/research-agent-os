from __future__ import annotations
import re
from datetime import date, datetime
from .detectors import regex_hits, ExtraDetector, BHT_FLEX
from .policy import Policy
from .vault import Vault


def _name_variants(v: str) -> list[str]:
    parts = [p for p in re.split(r"[\s,.]+", v) if len(p) >= 3]
    return sorted({v.strip(), *parts}, key=len, reverse=True)


def scrub_text(text: str, vault: Vault, known: list[tuple[str, str]],
               extra: ExtraDetector | None = None) -> str:
    """known = (kind, value) identifiers belonging to this record (strongest signal)."""
    # 1. exact known identifiers (+ name parts), longest first, case-insensitive
    for kind, val in known:
        variants = _name_variants(val) if kind in ("PERSON", "ADDRESS") else [val.strip()]
        for var in variants:
            if var:
                text = re.sub(re.escape(var), lambda m: vault.token_for(kind, val), text, flags=re.I)
    text = re.sub(r"(\[[A-Z_]+_\d{4}\])(?:\s+\1)+", r"\1", text)   # 'Nimal Perera' -> one token, not two
    # 1b. any BHT already in the vault (this record's or another's), in any spacing/separator -> its existing code
    text = BHT_FLEX.sub(lambda m: vault.token_if_known("BHT", m.group(0)) or m.group(0), text)
    # 2. regex detectors for stray identifiers
    for kind, hit, _, _ in sorted(regex_hits(text), key=lambda h: -len(h[1])):
        text = text.replace(hit, vault.token_for(kind, hit))
    # 3. optional local NER
    if extra:
        for kind, hit in extra(text):
            if hit and hit in text:
                text = text.replace(hit, vault.token_for(kind, hit))
    return text


def _age(dob: str, ref: date) -> str:
    d = datetime.fromisoformat(dob[:10]).date()
    return str(ref.year - d.year - ((ref.month, ref.day) < (d.month, d.day)))


def pseudonymise(rec: dict, pol: Policy, vault: Vault, extra: ExtraDetector | None = None,
                 ref_date: date | None = None) -> dict:
    ref_date = ref_date or date.today()
    known = [(pol.id_kinds.get(c, "ID"), str(rec[c])) for c, a in pol.columns.items()
             if a == "id" and rec.get(c) not in (None, "")]
    out = {pol.record_id: rec[pol.record_id]}
    for col, val in rec.items():
        a = pol.action(col)
        if a == "keep" and col != pol.record_id:
            out[col] = val
        elif a == "id" and val not in (None, ""):
            out[col] = vault.token_for(pol.id_kinds.get(col, "ID"), str(val))
        elif a == "text" and val:
            out[col] = scrub_text(str(val), vault, known, extra)
        elif a == "age" and val:
            out[col + "_age_years"] = _age(str(val), ref_date)
        # drop / unknown -> omitted
    return out


def prime_vault(records, pol: Policy, vault: Vault) -> None:
    """Tokenise EVERY known identifier up front, so the egress gate knows all of them
    (a raw name of a patient the agent has not opened yet is still blocked)."""
    for rec in records:
        for c, a in pol.columns.items():
            if a == "id" and rec.get(c) not in (None, ""):
                vault.token_for(pol.id_kinds.get(c, "ID"), str(rec[c]))
