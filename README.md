# Research Agent OS

**A privacy-first, modular multi-agent coordination, policy-driven model routing, and local-first de-identification framework built to help clinical and research teams automate routine work safely.**

> [!IMPORTANT]
> **Synthetic Data Only by Default:** Develop, test, and contribute using **synthetic data only**. Processing real patient data requires formal institutional IRB / ethics and data-governance approval, locally validated de-identification recall, and approved compute lanes. See [SECURITY.md](SECURITY.md) and [OBJECTIVES.md](OBJECTIVES.md).

---

## Why This Exists

Clinical and academic research teams lose hours every week to fragmented routine work—screening literature, reconciling study trackers, preparing ethics/IRB submissions, summarizing non-patient notes, and re-explaining context across multiple AI tools.

**Research Agent OS** provides three composable, deterministic-first building blocks:

1. **Multi-Agent Handoff & Unified Memory (`src/agent_handoff/`)**
   - MCP server, realtime event bus, vault markdown bridge, and zero-lock SQLite FTS5 memory index so coding assistants, desktop agents, and background workers share tasks and context cleanly.
2. **Policy-Driven Model Router (`src/model_routing/`)**
   - Routes tasks by role and data sensitivity (`P1` public, `P2` internal/de-identified, `P3` patient-identifiable) using `config/model_policy.example.json`, demoting routine P1/P2 work to low-cost/local lanes while failing closed on P3.
3. **Local-First De-Identification Harness (`src/deid_harness/`)**
   - Reversible pseudonymisation (`Vault`), deterministic + local NER detectors, full-payload egress gate (`EgressBlocked`), offline human-gated re-identification, and recall evaluation tools.

Read [OBJECTIVES.md](OBJECTIVES.md) for the full mission, measurable KPIs, phased clinical/research team adoption roadmap, and contributor tracks, and [ARCHITECTURE.md](ARCHITECTURE.md) for system design diagrams.

---

## System Architecture

![Research Agent OS Architecture](docs/assets/research-agent-os-architecture.png)

See [ARCHITECTURE.md](ARCHITECTURE.md) for the component breakdown, P1/P2/P3 data-flow schematic, and Mermaid source diagram.

---

## Quickstart

### 1. Environment Setup (Python >= 3.10)
```bash
git clone <your-repo-url>
cd research-agent-os
cp .env.example .env
pip install -e ".[dev]"
```
*(Optional extras: `pip install -e ".[mcp,llm]"` for MCP server transport and LLM client SDKs.)*

### 2. Verify Privacy Hygiene & Run Tests
Run the automated leak/PII hygiene check and all unit/integration tests:
```bash
python scripts/repo_hygiene_check.py
pytest
```

### 3. Inspect Model Routing Policy
Preview how roles and sensitivity tiers resolve against the example policy:
```bash
python src/model_routing/model_route.py --policy config/model_policy.example.json --list
python src/model_routing/model_route.py --policy config/model_policy.example.json --role research_synthesis --json
python src/model_routing/model_route.py --policy config/model_policy.example.json --tier t3h --data-class P3 --json
```

### 4. Try the De-Identification Harness (Synthetic Data Only)
```bash
python -m unittest discover -s tests/agent_handoff -v
pytest tests/deid_harness -v
```
See [src/deid_harness/README.md](src/deid_harness/README.md) for CLI usage (`pseudo_cli`, `annotate`, `eval`, `agent`, `rehydrate`).

---

## Repository Layout

```text
research-agent-os/
├── config/
│   └── model_policy.example.json              # Sanitized tier/role/privacy routing policy template
├── docs/
│   └── assets/
│       └── research-agent-os-architecture.png # Visual system architecture schematic
├── scripts/
│   └── repo_hygiene_check.py                  # Zero-secret & zero-PII CI gate
├── src/
│   ├── agent_handoff/              # MCP mailbox, realtime bus, vault bridge, FTS5 memory
│   ├── model_routing/              # Quota- and privacy-aware model router
│   └── deid_harness/               # Reversible local pseudonymisation & egress gate
├── tests/
│   ├── agent_handoff/              # Mailbox, bus, vault bridge & memory tests
│   ├── model_routing/              # Policy routing & P3 fail-closed tests
│   └── deid_harness/               # Synthetic de-id, gate, NER & CLI tests
├── ARCHITECTURE.md                 # Component & P1/P2/P3 data-flow architecture
├── OBJECTIVES.md                   # Team adoption roadmap, KPIs & contributor tracks
├── CONTRIBUTING.md                 # Synthetic-only & PR safety rules
├── SECURITY.md                     # PHI/P3 boundaries & disclosure policy
└── pyproject.toml
```

---

## Contributing & License

- **Contributing:** See [CONTRIBUTING.md](CONTRIBUTING.md). All PRs must pass `scripts/repo_hygiene_check.py` and `pytest` using synthetic fixtures only.
- **License:** [MIT](LICENSE)
