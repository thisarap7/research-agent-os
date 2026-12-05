"""Column policy. Actions: id (tokenise + feed free-text scrub), drop, text (scrub),
age (DOB -> whole years), keep. Dates are 'keep' by decision - listed explicitly."""
from __future__ import annotations
import json
from dataclasses import dataclass, field


@dataclass
class Policy:
    columns: dict[str, str]              # column -> action
    id_kinds: dict[str, str] = field(default_factory=dict)  # id column -> token kind
    record_id: str = "record_id"          # study key, sent to LLM as-is (must be non-identifying)
    default: str = "drop"                 # unknown columns are DROPPED (fail closed)

    @classmethod
    def load(cls, path: str) -> "Policy":
        return cls(**json.load(open(path, encoding="utf-8")))

    def action(self, col: str) -> str:
        return "keep" if col == self.record_id else self.columns.get(col, self.default)


def bht_only(header: list[str], bht_col: str, record_id: str = "record_id") -> Policy:
    """BHT is the ONLY identifier (owner statement: names/addresses are removed upstream by humans - not verified here).
    Every other column is kept but still scrubbed as text (regex detectors, cue NER, vault-value check) as a safety net."""
    if bht_col not in header:
        raise ValueError(f"BHT column '{bht_col}' not in CSV header")
    cols = {c: "text" for c in header if c not in (bht_col, record_id)}
    cols[bht_col] = "id"
    return Policy(columns=cols, id_kinds={bht_col: "BHT"}, record_id=record_id)
