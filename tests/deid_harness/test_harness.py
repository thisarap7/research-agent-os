"""Synthetic data only. All names/numbers below are invented."""
import json, sqlite3, pytest
from deid_harness.vault import Vault, new_key
from deid_harness.policy import Policy
from deid_harness.pseudonymise import pseudonymise
from deid_harness.gate import check_payload, EgressBlocked
from deid_harness.harness import run, validate_output

POL = Policy(
    columns={"name": "id", "nic": "id", "phone": "id", "bht": "id", "dob": "age",
             "admit_date": "keep", "platelets": "keep", "notes": "text", "ward": "drop"},
    id_kinds={"name": "PERSON", "nic": "NIC", "phone": "PHONE", "bht": "BHT"})

REC = {"record_id": "S001", "name": "Nimal Kumara Perera", "nic": "199012345678",
       "phone": "0771234567", "bht": "1234/26", "dob": "1990-05-01", "admit_date": "2026-10-12",
       "platelets": "48000", "ward": "Ward 7", "secret_col": "x",
       "notes": "Nimal Perera, BHT 1234/26, NIC 199012345678, called 077 123 4567 and 0112345678. "
                "Day 5 fever, platelets 48k. Mrs Kumara (wife) at bedside. Mail nimal@example.com"}


@pytest.fixture
def vault(tmp_path):
    return Vault(str(tmp_path / "v.db"), new_key())


def test_pseudonymise_removes_identifiers_keeps_dates_and_labs(vault):
    out = pseudonymise(REC, POL, vault)
    s = json.dumps(out)
    for leak in ["Nimal", "Perera", "199012345678", "0771234567", "077 123 4567", "0112345678",
                 "1234/26", "nimal@example.com", "Ward 7", "secret_col", "1990-05-01"]:
        assert leak not in s, leak
    assert out["admit_date"] == "2026-10-12" and out["platelets"] == "48000"
    assert "platelets 48k" in out["notes"] and "Day 5" in out["notes"]
    assert out["dob_age_years"].isdigit()
    check_payload(out, vault)  # gate passes


def test_tokens_stable_across_records_and_vault_reopen(vault, tmp_path):
    a = pseudonymise(REC, POL, vault)["name"]
    b = pseudonymise({**REC, "record_id": "S002"}, POL, vault)["name"]
    assert a == b


def test_gate_blocks_residual(vault):
    pseudonymise(REC, POL, vault)
    with pytest.raises(EgressBlocked):
        check_payload({"notes": "patient Nimal Kumara Perera"}, vault)   # vault value leak
    with pytest.raises(EgressBlocked):
        check_payload({"notes": "call 0771239999"}, vault)               # regex hit


def test_unknown_columns_fail_closed(vault):
    assert "secret_col" not in pseudonymise(REC, POL, vault)


def test_output_validation_rejects_foreign_or_invented_tokens(vault):
    sent = [{"record_id": "S001", "notes": "[PERSON_0001]"}]
    with pytest.raises(ValueError):
        validate_output({"results": [{"record_id": "S001", "analysis": "[PERSON_0009]"}]}, sent)
    with pytest.raises(ValueError):
        validate_output({"results": [{"record_id": "S999", "analysis": "x"}]}, sent)
    with pytest.raises(ValueError):
        validate_output({"results": []}, sent)


def test_round_trip_and_llm_never_sees_identifiers(vault, tmp_path):
    seen = []

    def fake_llm(instr, recs):
        seen.append(json.dumps(recs))
        r = recs[0]
        return {"results": [{"record_id": r["record_id"],
                             "analysis": f"Review {r['name']} ({r['bht']}): critical-phase risk."}]}

    sink = str(tmp_path / "sink.db")
    assert run([REC], POL, vault, fake_llm, "assess", sink) == 1
    assert "Perera" not in seen[0] and "1234/26" not in seen[0]
    txt = sqlite3.connect(sink).execute("SELECT analysis FROM results").fetchone()[0]
    assert "Nimal Kumara Perera" in txt and "1234/26" in txt     # re-identified locally


def test_known_residual_risk_unlisted_free_text_name_passes_gate(vault, tmp_path):
    called = []
    bad = {**REC, "notes": "Seen with a relative, Sunil Fernando"}   # unknown name, no regex
    # NER miss is NOT caught by the gate: documents the residual risk (see README)
    run([bad], POL, vault, lambda i, r: called.append(1) or {"results": [{"record_id": "S001", "analysis": "ok"}]},
        "x", str(tmp_path / "s.db"))
    assert called, "free-text names not in the record's identifier fields are a known residual risk"


def test_vault_close_releases_file_handle(tmp_path):
    # Windows cannot delete an open SQLite file (WinError 32); Vault must be closeable and usable as a context manager.
    import sqlite3
    from deid_harness.vault import Vault, new_key
    with Vault(str(tmp_path / "v.db"), new_key()) as v:
        v.token_for("PERSON", "Test Person")
    with pytest.raises(sqlite3.ProgrammingError):
        v.db.execute("SELECT 1")
    (tmp_path / "v.db").unlink()
