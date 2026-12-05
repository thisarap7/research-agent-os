# Architecture

Research Agent OS separates **coordination**, **model selection**, and **clinical data protection** into three independent, composable layers so clinical and research teams can adopt each piece incrementally.

```mermaid
flowchart LR
    User["Clinician / Researcher / IDE Agent"] -->|"P1 / P2 task or handoff"| Handoff["agent_handoff (MCP + Bus + FTS5 Memory)"]
    User -->|"Select lane by role & data class"| Router["model_routing (Policy + Quota + P3 Guard)"]
    User -->|"Clinical / sensitive records (local only)"| Deid["deid_harness (Pseudonymise + Egress Gate)"]

    Deid -->|"Reversible tokens only + Egress check"| Router
    Deid <-->|"Local encrypted mapping"| Vault[("Local SQLite Vault")]

    Router -->|"P1/P2: low-cost / local / standard lanes"| StandardLLM["Standard or Local LLM Lanes"]
    Router -->|"P3: approved lane only (else fail closed)"| ApprovedLLM["Approved P3 Provider / On-Prem LLM"]

    Handoff <-->|"Zero-lock read/write"| MemoryDB[("FTS5 Memory & Vault Bridge")]
```

---

## 1. `src/agent_handoff/` — Cross-Tool Coordination & Memory

- **`server.py` / `handoff_bus.py` / `handoff_dispatch.py`:** Expose MCP tools (`send_handoff`, `list_handoffs`, `read_handoff`, `claim_handoff`, `complete_task`) and a local wakeup bus so multiple AI assistants or background workers coordinate via a single mailbox rather than ad-hoc copy-pasting.
- **Environment-Parameterized Worker Bridge (`mint_jobs.py`, `mint_codex.py`):** Optional SSH-forced-command client configured via `AGENT_OS_SSH_TARGET` and `AGENT_OS_SSH_KEY` to delegate jobs to an always-on worker node without exposing network topology in code.
- **`banda_memory.py` / `memory_ingest.py` / `memory_governance_audit.py`:** Deterministic Markdown + fact ingestor backed by SQLite FTS5 (`PRAGMA journal_mode=WAL`), paired with a read-only privacy/governance audit (`looks_p3`, `looks_secret`).
- **`handoff_vault_bridge.py` / `rebuild_work_index.py`:** Writes concise dated handoff notes into project folders and rebuilds a zero-token markdown index.

## 2. `src/model_routing/` — Policy-Driven Routing & Quota Longevity

- Reads `config/model_policy.example.json` (or `$MODEL_POLICY_PATH`) to resolve a `--role` or `--tier` into an ordered `[provider, model]` chain.
- **Quota-Aware Demotion:** For `P1` and `P2` workloads, if primary seat utilization exceeds `seat_thresholds.demote_pct`, the router shifts the primary seat to the end of the chain and selects configured low-cost/local lanes first.
- **Fail-Closed P3 Enforcement:** When `--data-class P3` is specified, only providers in `P3_ALLOWED_PROVIDERS` (or an explicitly configured `privacy.p3_fallback` in local policy) are permitted. If credentials are missing or the seat is exhausted without an explicit approved fallback, the router exits non-zero and refuses execution.

## 3. `src/deid_harness/` — Local-First Pseudonymisation & Egress Gate

1. **Policy (`policy.py`):** Explicit column classification (`id`, `age`, `keep`, `text`, `drop`). Unknown columns are **dropped** (fail closed).
2. **Detectors & Local NER (`detectors.py`, `ner.py`):** Deterministic regexes for identifiers (reference Sri Lankan NIC/BHT/phone profile—extensible for other health systems) plus cue-layer NER and optional loopback-only local Ollama verification.
3. **Vault & Pseudonymisation (`vault.py`, `pseudonymise.py`):** Replaces identifiers consistently with reversible tokens (e.g., `[PERSON_0001]`, `[BHT_0001]`) stored locally with `DEID_VAULT_KEY`.
4. **Egress Gate (`gate.py`):** Scans the *entire* outbound payload (`system`, `messages`, `tools`) for regex matches or any primed vault value before an LLM call; raises `EgressBlocked` on any hit.
5. **Offline Re-Identification (`rehydrate.py`):** Requires an interactive TTY (`human-only`) and writes re-identified outputs locally without printing sensitive values to console logs.
