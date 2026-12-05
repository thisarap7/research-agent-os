# Objectives & Team Adaptation Guide

## 1. Core Mission

**Research Agent OS** provides a modular, privacy-first multi-agent infrastructure designed to be **implemented and adapted by clinical and research teams** to automate routine operational, literature, documentation, and data-curation work.

The primary goal is to **reduce routine administrative and research overhead by 50–70%**, measured in **net minutes saved after clinician or researcher review**, using:
- **Deterministic scripts first**, with LLM agents applied only where judgement, synthesis, or unstructured extraction adds value.
- **Strict clinical privacy boundaries**, ensuring patient-identifiable data (P3) never reaches unapproved external endpoints.
- **Human-in-the-loop accountability**, where agents prepare verified drafts, exception reports, and action items while humans approve all external communications and clinical/academic submissions.

---

## 2. Core Objectives & Measurable KPIs

### Objective 1: Privacy-First Data Governance (P1 / P2 / P3 Tiering & Local De-Identification)
- **Goal:** Enable teams to classify data into explicit sensitivity tiers and prevent accidental leakage of Protected Health Information (PHI / P3) or credentials.
- **Data Classes:**
  - **P1 (Public / Administrative):** Literature search, public guidelines, schedules, non-sensitive project trackers.
  - **P2 (Internal / De-Identified Research):** Coded datasets, de-identified clinical extracts, and internal analyses containing zero direct identifiers.
  - **P3 (Patient-Identifiable / Restricted):** Records containing names, national IDs, hospital/ward admission numbers, phone numbers, addresses, or linkage keys.
- **Capabilities:**
  - Local-first reversible pseudonymisation (`deid_harness`) with encrypted SQLite vault mapping (`DEID_VAULT_KEY`).
  - Fail-closed egress gate checking outbound payloads before any LLM call.
  - Automated hygiene & leak scanning (`scripts/repo_hygiene_check.py`).
- **KPI:** Zero unmasked P3 identifiers or secrets in outbound LLM payloads, logs, or version control.

### Objective 2: Multi-Agent Continuity & Cross-Tool Handoff
- **Goal:** Eliminate context loss when clinicians and researchers switch between AI coding assistants, desktop chat tools, and always-on background workers across shifts or devices.
- **Capabilities:**
  - **MCP Handoff Mailbox (`agent_handoff`):** Persistent SQLite-backed task handoffs, status tracking, and reply threading across heterogeneous agents.
  - **Realtime Bus & Hook Integration:** Event-driven wakeups without polling loops.
  - **Vault Bridge & Zero-Lock Unified Memory:** Append-only Markdown handoff notes and FTS5-indexed project briefs/decisions readable concurrently without lock contention.
- **KPI:** Seamless task resumption across tools/sessions without re-prompting background context; zero SQLite lock failures.

### Objective 3: Policy-Driven, Cost- & Quota-Aware Model Routing
- **Goal:** Automatically match each routine task to the most cost-effective and privacy-compliant model tier without manual model switching.
- **Capabilities:**
  - Declarative routing policy (`config/model_policy.example.json`) mapping task roles (e.g., `literature_search`, `research_synthesis`, `clinical_research`, `code_review`) to ordered model chains.
  - Utilization/quota-aware demotion for P1/P2 work (shifting routine triage to low-cost or local lanes when primary quotas reach configured thresholds).
  - **Strict P3 Isolation:** P3 workloads route *only* to explicitly approved P3 providers and fail closed (refusing execution) rather than silently falling back to unapproved third-party APIs.
- **KPI:** >=80% of routine low-complexity turns handled by low-cost/local lanes while preserving primary reasoning capacity for complex synthesis and approved P3 work.

### Objective 4: Modular Routine Workflow Packs for Clinical & Research Teams
- **Goal:** Give teams a reusable blueprint to build deterministic-first, auditable workflows for recurring team burdens:
  1. **Literature Monitoring & Structured Data Extraction:** Periodic screening of preprints/journals (e.g., medRxiv, PubMed, Europe PMC) and schema-validated extraction with verbatim source quotes.
  2. **Manuscript, Grant & IRB/Ethics Submission Ops:** Automated checklist validation, reporting-guideline verification, and revision-response tracking.
  3. **Meeting & Ward/Lab Action Extraction:** Extracting action items, owners, and deadlines from non-patient notes with deterministic line-number quote verification (`UNVERIFIED_QUOTE` / `MISSING_OWNER` flags).
  4. **Cohort & Registry QA:** Schema validation, missingness checks, and synthetic-first pipeline testing prior to ethics-approved execution.
  5. **Human-in-the-Loop Approval Gates:** Mandatory staging and explicit owner sign-off before sending emails, posting updates, or modifying governed production records.
- **KPI:** Positive net time saved (`baseline_minutes - review_minutes > 0`) per automated workflow run, with zero unverified external sends.

### Objective 5: Institutional Adaptability & Safe Open-Source Extensibility
- **Goal:** Allow any hospital unit, university lab, or epidemiology group to fork and deploy the system in their own environment without inheriting another institution's hardcoded paths, IPs, or ID formats.
- **Capabilities:**
  - Zero hardcoded hostnames, IPs, personal paths, or credentials; all environment configuration via `.env` and JSON/YAML templates.
  - Pluggable regional identifier detectors (e.g., adapting `deid_harness/detectors.py` from the reference hospital/national ID profile to local MRN, NHS, SSN, or national ID formats).
  - Mandatory synthetic-data-only CI test suites.
- **KPI:** Clean deployment from template in under 30 minutes using only synthetic data and local environment variables.

---

## 3. Phased Team Adoption Roadmap

Clinical and research teams should adopt this repository incrementally:

| Phase | Scope & Data Class | Activities | Exit / Safety Gate |
|---|---|---|---|
| **Phase 0: Synthetic Sandbox** | Synthetic data only | Clone repo, configure `.env`, run `repo_hygiene_check.py` and `pytest`, review `SECURITY.md` with local IT/data governance. | All tests pass on synthetic fixtures; local governance sign-off obtained. |
| **Phase 1: Admin & Literature (P1)** | Public literature, schedules, SOPs | Enable `model_routing` and `agent_handoff` for literature digests, meeting-note action extraction, and submission checklists. | Measurable net minutes saved; human review required on all outputs. |
| **Phase 2: De-Identified Research (P2)** | Coded / de-identified datasets | Adapt `deid_harness/detectors.py` and `policy.py` for local ID formats; evaluate free-text NER recall on an independently annotated synthetic/consented corpus (`200–300` notes). | Documented per-class recall & residual risk approved by local IRB/ethics board. |
| **Phase 3: Approved Clinical Ops (P3)** | Patient-identifiable records | Connect only institutionally approved local/on-prem or BAA/DPA-covered LLM lanes in `model_policy.json`; keep P3 failover fail-closed unless explicitly approved. | Formal IRB/ethics + institutional security approval; continuous audit logging active. |

---

## 4. Open Contributor Roadmap

We welcome contributions from clinicians, bioinformaticians, research engineers, and healthcare IT teams:

- **Regional Identifier Detector Packs:** Pluggable `detectors.py` profiles for diverse health systems (e.g., NHS numbers, US MRN/HIPAA Safe Harbor, EU national IDs, REDCap/FHIR export schemas).
- **Cross-Platform Worker Parity:** Clean Linux/macOS daemon and SSH transport adapters for `agent_handoff` alongside Windows support.
- **Clinical & Research Workflow Templates:** Modular, synthetic-tested packs for systematic review screening, CONSORT/STROBE/TRIPOD checklist auditing, and Kobo/REDCap/FHIR quality checks.
- **De-Identification Benchmarking:** Non-circular evaluation corpora (synthetic multi-language clinical notes) and open recall benchmarks for local NER models.
- **Observability & Time-Savings Telemetry:** Lightweight local dashboards tracking token efficiency, quota longevity, and net clinician minutes saved.
