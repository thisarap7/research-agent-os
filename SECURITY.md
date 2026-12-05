# Security & Clinical Data Governance Policy

## 1. Synthetic Data & IRB / Ethics Requirement

- This repository is distributed for **development, evaluation, and adaptation using synthetic data only**.
- Before running any component on real patient data (`P3`), adopting teams must obtain:
  1. Formal institutional **IRB / ethics and data-governance approval**.
  2. Independent recall measurement on an annotated local validation set (for any free-text de-identification workflow).
  3. Approved compute/LLM lanes (on-premises local models or institutionally contracted, BAA/DPA-covered providers).

## 2. Explicit Non-Guarantees (`deid_harness`)

- Deterministic regexes and cue-layer NER in `src/deid_harness/` are **high-recall aids, not a mathematical guarantee of zero residual PHI**, particularly for unformatted names, abbreviations, or transliterated free text that do not appear in structured identifier columns.
- Always keep the egress gate (`gate.py`) enabled, test with `eval.py`, and treat free-text clinical notes as sensitive until validated for your site.

## 3. Fail-Closed Defaults

- Unknown tabular columns in `deid_harness/policy.py` are **dropped** by default.
- P3 routing in `src/model_routing/model_route.py` **refuses execution** (`exit 3`) when no approved P3 provider is available and `privacy.p3_fallback` is `null`.
- Vault encryption keys (`DEID_VAULT_KEY`) and provider API keys must live in your OS secret store or `.env` (gitignored), never in source files or alongside the vault database.

## 4. Reporting a Security Issue

If you discover a leak-gate bypass, credential exposure risk, or safety regression:
- **Do not** open a public issue with live exploit payloads or real sensitive data.
- Report the issue privately to the repository maintainers via GitHub Security Advisories (Private Vulnerability Reporting) with minimal synthetic reproduction steps.
