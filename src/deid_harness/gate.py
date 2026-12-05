"""Egress gate: last check before anything leaves the machine. Fail closed."""
from __future__ import annotations
import json, re
from .detectors import regex_hits, BHT_FLEX
from .vault import Vault


class EgressBlocked(RuntimeError):
    pass


def check_payload(payload: object, vault: Vault) -> None:
    s = json.dumps(payload, ensure_ascii=False)
    s_tok_stripped = re.sub(r"\[[A-Z_]+_\d{4}\]", "", s)   # ignore our own tokens
    problems = [f"{k}:{h}" for k, h, _, _ in regex_hits(s_tok_stripped)]
    low = s_tok_stripped.casefold()
    for v in vault.all_values():                      # any vault value still present?
        if len(v.strip()) >= 3 and v.casefold() in low:
            problems.append("vault-value-leak")
    for m in BHT_FLEX.finditer(s_tok_stripped):         # known BHT in a different spacing/separator
        if vault.token_if_known("BHT", m.group(0)):
            problems.append("BHT:vault-bht-variant")
    if problems:
        raise EgressBlocked(f"{len(problems)} residual identifier(s): "
                            f"{sorted({p.split(':')[0] for p in problems})}")
