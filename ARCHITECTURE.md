# Architecture

Research Agent OS separates **coordination**, **model selection**, and **clinical data protection** into three independent, composable layers so clinical and research teams can adopt each piece incrementally.

![Research Agent OS Architecture](docs/assets/research-agent-os-architecture.png)

## Data-Flow & Governance Schematic (Mermaid)

```mermaid
flowchart LR
    subgraph Team["Clinical & Research Team Layer"]
        Users["Clinicians & Researchers"]
        Agents["IDE & Desktop AI Agents (Claude / Codex / Gemini / Local)"]
        Workflows["Routine Workflows (Lit Screening, IRB/Manuscript Ops, Cohort QA, Actions)"]
        Users --> Agents --> Workflows
    end

    subgraph Coord["Coordination & Memory (src/agent_handoff)"]
        Mailbox["MCP Handoff Mailbox & Event Bus"]
        Memory["Zero-Lock FTS5 Memory & Vault Bridge"]
        VaultStore[("SQLite FTS5 + Markdown Vault")]
        ApprovalGate["Human Approval Gate (No Unverified External Sends)"]
        Mailbox --> Memory
        Memory <--> VaultStore
        Memory --> ApprovalGate
    end

    subgraph LocalOnly["Local Privacy & De-Identification (src/deid_harness) — LOCAL ONLY"]
        Detectors["Deterministic Detectors + Cue NER"]
        Pseudo["Reversible Pseudonymiser"]
        LocalVault[("Encrypted Local Vault (DEID_VAULT_KEY)")]
        EgressGate["Fail-Closed Egress Gate (Blocks raw PHI/P3)"]
        Rehydrate["Offline TTY Re-Identification (Human-only)"]
        Detectors --> Pseudo
        Pseudo <--> LocalVault
        Pseudo --> EgressGate
        LocalVault -.-> Rehydrate
    end

    subgraph Routing["Policy Model Router (src/model_routing) & Compute Lanes"]
        Router["Policy-Driven Router (P1 / P2 / P3 + Quota Demotion)"]
        StandardLLM["Low-Cost / Local / Standard LLM Lanes"]
        ApprovedLLM["Approved P3 / On-Prem LLM Lane (Fail-Closed: No Unapproved Failover)"]
        Router -->|"P1 / P2: Public & De-Identified"| StandardLLM
        Router -->|"P3: Patient-Identifiable"| ApprovedLLM
    end

    Workflows -->|"P1 / P2 tasks & shift handoffs"| Mailbox
    Workflows -->|"Sensitive / clinical records"| Detectors
    ApprovalGate -->|"Approved P1 / P2 outbound payloads"| Router
    EgressGate -->|"Verified tokenised payloads only"| Router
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
4. **Egress Gate (`gate.py`):** Scans the _entire_ outbound payload (`system`, `messages`, `tools`) for regex matches or any primed vault value before an LLM call; raises `EgressBlocked` on any hit.
5. **Offline Re-Identification (`rehydrate.py`):** Requires an interactive TTY (`human-only`) and writes re-identified outputs locally without printing sensitive values to console logs.
