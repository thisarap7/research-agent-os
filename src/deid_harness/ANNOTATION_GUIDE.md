# Annotation guide (free-text recall set)

Use ONLY synthetic notes, or real notes that are consented AND covered by ethics/data-governance approval. Work locally; never
paste notes into Claude or any cloud tool. `python -m deid_harness.annotate init --notes notes.csv --out to_annotate.csv`.

Mark in the `text_marked` column:
- `[[PERSON:name]]` every personal name of anyone (patient, relative, staff, informant). Include bare surnames, first names only,
  lower-case names, nicknames, Sinhala/Tamil script and transliterations, and names in kin phrases ("aiya [[PERSON:Sunil]]").
  Do NOT include titles or kin words (Mr, wife) - mark the name only.
- ADDRESS is optional: no address column is stored, so it is not annotated or certified. If a note does contain a street address, tag it
  `[[ADDRESS:...]]` anyway (it is scored only if present). Place names (village/town) are NOT tagged under the current protocol.
- `[[PHONE:..]]` `[[NIC:..]]` `[[BHT:..]]` `[[EMAIL:..]]` exactly as written in the note.
- `{{phrase}}` clinical phrases that MUST survive (diagnoses, drugs, counts) - this measures over-redaction.
- No nesting. Tag every occurrence. When unsure, tag it (recall matters more than precision).

Sample: aim for >=300 identifier spans per class you intend to certify (the scorer flags n<30 as uncertifiable; with 0 misses,
~60 spans are needed just to put the 95% lower bound near 0.95). Sample notes randomly across wards/clinicians/languages, not
only "clean" ones. Prefer 2 independent annotators and report agreement (not yet built into the scorer).
Then: `annotate check file.csv` -> `annotate score file.csv --min-lower 0.95 --misses-out misses.jsonl` (misses are identifiable; keep local).
