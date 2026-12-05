import json, os, subprocess, sys, pathlib, pytest
from deid_harness.vault import Vault, new_key
from deid_harness.pseudonymise import scrub_text, prime_vault
from deid_harness.policy import Policy
from deid_harness.gate import check_payload, EgressBlocked
from deid_harness.rehydrate import rehydrate_strict

REPO = str(pathlib.Path(__file__).resolve().parents[2] / "src")
POL = Policy(columns={"bht": "id", "notes": "text"}, id_kinds={"bht": "BHT"})
RECS = [{"record_id": "R1", "bht": "1234/26"}, {"record_id": "R2", "bht": "2211/26"}]


@pytest.fixture
def vault(tmp_path):
    with Vault(str(tmp_path / "v.db"), new_key()) as v:
        prime_vault(RECS, POL, v)
        yield v


@pytest.mark.parametrize("form", ["BHT 1234/26", "bht-1234/26", "B.H.T. No: 1234/26", "1234/26", "1234 / 26", "1234-26",
                                  "1234\\26", "1234/ 26", "BHT no 1234/2026", "bht1234/26", "BHT:1234/26"])
def test_every_written_form_of_a_bht_gets_the_same_code(vault, form):
    code = vault.token_for("BHT", "1234/26")
    out = scrub_text(f"seen {form} today", vault, [("BHT", "1234/26")], None)
    assert code in out and "1234" not in out
    check_payload({"t": out}, vault)


def test_other_patients_bare_bht_in_text_is_tokenised_not_leaked(vault):
    out = scrub_text("same ward as 2211 / 26", vault, [("BHT", "1234/26")], None)
    assert vault.token_for("BHT", "2211/26") in out and "2211" not in out


def test_dates_and_clinical_numbers_untouched(vault):
    t = "Admitted 2026-10-12, platelets 48000, day 5, BP 100/60, 12/26 weeks"
    assert scrub_text(t, vault, [], None) == t


def test_gate_blocks_variant_that_slipped_through(vault):
    with pytest.raises(EgressBlocked):
        check_payload({"t": "patient 1234 / 26 is well"}, vault)


def test_bht_only_cli_then_decode_back(tmp_path):
    (tmp_path / "c.csv").write_text(
        "BHT,admit_date,platelets,notes\n1234/26,2026-10-12,48000,Day 5 fever. Same as 2211 / 26 last week.\n"
        "2211/26,2026-10-14,95000,BHT no 2211/2026 review.\n", encoding="utf-8")
    key = new_key(); env = {**os.environ, "DEID_VAULT_KEY": key, "PYTHONPATH": REPO}
    run = lambda *a: subprocess.run([sys.executable, "-m", "deid_harness.pseudo_cli", *a], cwd=tmp_path, env=env,
                                    capture_output=True, text=True)
    r = run("run", "--csv", "c.csv", "--bht-only", "BHT", "--vault", "v.db", "--out", "t.jsonl")
    assert r.returncode == 0, r.stderr
    body = (tmp_path / "t.jsonl").read_text(encoding="utf-8")
    assert "1234" not in body and "2211" not in body and "[BHT_0001]" in body and "[BHT_0002]" in body
    assert "2026-10-12" in body and "48000" in body                          # dates and values kept
    assert run("verify", "t.jsonl", "--vault", "v.db").returncode == 0
    with Vault(str(tmp_path / "v.db"), key) as v:                             # decode back to the SAME BHT numbers
        text, unknown = rehydrate_strict("[BHT_0001] and [BHT_0002]", v)
    assert text == "1234/26 and 2211/26" and not unknown
