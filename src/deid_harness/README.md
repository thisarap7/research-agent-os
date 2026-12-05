# deid_harness

Local-first pseudonymise -> LLM -> re-identify pipeline (option A: reversible tokens).
Develop and test on **synthetic data only**. Real data needs institutional IRB / ethics and data-governance approval first.

## Decisions
- Calendar dates are kept (owner decision). DOB columns are converted to age in years (`age` action).
- Unknown columns are **dropped** (fail closed).
- Vault key lives in `DEID_VAULT_KEY` (store in Windows Credential Manager, not beside the vault).
- Sink DB is local and holds identifiable data. Do **not** point it at cloud Supabase.

## Guarantees / non-guarantees
- Known identifiers in a record (name, NIC, phone, BHT, address columns) are tokenised in structured fields and scrubbed from free text, plus regex for NIC/phone/BHT/email.
- Egress gate blocks payloads with regex hits or any vault value still present.
- **Not guaranteed:** names/places in free text that are not in the record's own identifier columns (see last test). Pass an `extra` detector (local NER via Ollama) and measure recall on an annotated synthetic set before real use.
- Output tokens are checked per record; foreign or invented tokens abort the batch.

## Usage
```python
from deid_harness.harness import run, read_csv, claude_llm
run(read_csv("cases.csv"), Policy.load("policy.json"), Vault("vault.db"), claude_llm(), "Assess dengue phase and warning signs.", "results.db")
```
Kobo / Supabase: add a local reader that returns `list[dict]` (token from env, pulled to this machine); the pipeline is source-agnostic.

## Local NER (free-text names / addresses)
`deid_harness/ner.py`: deterministic cue layer (titles, relation cues, informant cues, street addresses) +
optional local Ollama layer (loopback only, spans verified verbatim, **fails closed**). Wire it in with
`run(..., extra=combined_detector(use_ollama=True))`.

Measure: `python -m deid_harness.eval [--ollama]` (leak-based recall with Wilson 95% CI on seeded synthetic notes).
**The synthetic score is circular** (templates and rules authored together) - it is a regression guard, not an
estimate of real recall. Before real use: have a clinician annotate ~200-300 *synthetic-or-consented-and-approved*
notes (include Sinhala/Tamil transliterations, lower-case names, bare surnames, kin terms) and report recall per class.
Documented misses of the cue layer are in `tests/test_ner.py`.

## Multi-step agent (Python only; no Node SDK)
`deid_harness/agent.py`: `run_agent(prompt, records, policy, vault, model)` runs a tool loop (`list_cases`, `get_case`)
where the model sees tokens only.
- Vault is primed with every known identifier, so the gate also blocks names of patients the agent has not opened.
- Every model call is gated on the FULL payload (system + messages + tools); a hit aborts before anything is sent.
- Operator prompt is scrubbed first; tool inputs from the model are validated (unknown ids -> error, no file/DB access).
- Final answer is rejected if it contains tokens never shown to the model. Step cap bounds runaway loops.
- `agent.py` never re-identifies (a test enforces it). Re-identify after the finished analysis, offline:
  `python -m deid_harness.rehydrate out/analysis.tokenised.md --vault vault.db --out out/analysis.md`
- CLI: `python -m deid_harness.agent "Compare S001 and S002" --csv cases.csv --policy policy.json --vault vault.db [--ollama]`
  (needs `pip install anthropic`, `ANTHROPIC_API_KEY`, and `DEID_VAULT_KEY`).
- `service.py` (loopback HTTP) is kept but not required by the agent.
- A relative's first name outside the identifier columns leaked in an early test run (agent ran without cue NER);
  cue NER is now always on. Residual risk for names the cues miss is unchanged: see NER section.

## Subscription backend (synthetic testing only)
`--backend cli` runs the agent on the Claude Code CLI (`claude -p`, your subscription login) via `claude_cli.py`: all built-in
tools disabled, no settings/MCP, empty temp cwd, payload on stdin, JSON text protocol for tool calls. It does NOT test
`claude_model()`/native tool_use, and consumer-plan retention terms differ from a zero-retention API org. Do not use for real data.

## Reference Default Decision Record (adapt per institution)
- Free-text de-identification = cue-layer NER only (option A). No Ollama, no local ML NER, no structured-only mode, no human review gate.
- Approved P3 analysis model performs clinical reasoning only; it never performs de-identification.
- Consequence: free-text recall on real notes is UNMEASURED. Do not run real patient notes until (1) recall is measured on an
  independently annotated set and (2) institutional IRB / ethics and data-governance approval states this residual risk.
- BHT-only scope (owner statement, 2026-12-03): no names/addresses are stored; free text is cleaned upstream by humans. Harness job = replace BHT with a code and
  decode locally afterwards (`pseudo_cli run --bht-only <col>`; every written form of a BHT maps to one code). The upstream human cleaning is an UNVERIFIED
  assertion: audit a sample with `annotate score` (PERSON/PHONE/NIC) and state it in the ethics submission. Dates are kept, so BHT + date + age remain linkable inside the hospital.
