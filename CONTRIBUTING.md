# Contributing to Research Agent OS

Thank you for helping build safer, more practical agentic tooling for clinical and research teams!

## Non-Negotiable Safety Rules

1. **Synthetic Data Only:** Never commit real patient records, clinical notes, hospital/ward IDs, personal phone numbers, national IDs, or institution-specific internal registries—even in test fixtures or examples.
2. **Zero Secrets or Personal Infrastructure:** Never commit API keys, OAuth tokens, `.env` files, private SSH keys, personal email addresses, internal Tailscale/LAN IP addresses, chat/channel IDs, or hardcoded home directory paths.
3. **Explicit Caveats on Clinical Claims:** Any workflow or detector claiming clinical utility must document its assumptions, failure modes, and recall evaluation boundaries clearly.

---

## Development Setup

```bash
pip install -e ".[dev]"
```

Before opening a pull request, run **both** verification checks locally:

```bash
# 1. Automated leak, secret, IP, and PII hygiene check
python scripts/repo_hygiene_check.py

# 2. Full test suite (unittest + pytest)
pytest -v
```

---

## High-Impact Contribution Areas

See [OBJECTIVES.md](OBJECTIVES.md) for the full roadmap. Priority contributions include:
- **Regional Identifier Detector Profiles:** New pluggable modules under `src/deid_harness/` for additional national/hospital ID standards with synthetic unit tests.
- **Routine Workflow Packs:** Deterministic-first templates for literature screening, systematic review extraction, ethics/IRB checklists, and cohort QA.
- **Cross-Platform Parity:** Linux and macOS testing and transport improvements for `src/agent_handoff/` and `src/model_routing/`.
- **Non-Circular Evaluation Sets:** Independently authored synthetic clinical notes for measuring de-identification recall across languages and abbreviations.

---

## Pull Request Checklist

- [ ] Code uses environment variables or config templates—no hardcoded hostnames, IPs, or user paths.
- [ ] All new features include synthetic unit tests.
- [ ] `python scripts/repo_hygiene_check.py` exits `0`.
- [ ] `pytest -v` passes completely.
- [ ] Documentation (`README.md`, `OBJECTIVES.md`, or module docs) updated where behavior changes.
