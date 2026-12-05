"""deid_harness - local-first de-identification gate for LLM analysis.

Raw records never leave this machine. Flow:
  source (CSV / Kobo / Supabase reader) -> pseudonymise (typed tokens, local vault)
  -> egress gate (block on residual identifiers) -> LLM (sees tokens only)
  -> validate output tokens -> re-identify locally -> local sink.

Policy decisions (owner: T. Perera): reversible token substitution (option A);
calendar dates are KEPT (not treated as identifiers). Reversible pseudonymisation
is still personal data - ethics/data-governance approval needed before real data.
"""
