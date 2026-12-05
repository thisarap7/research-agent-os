import json, os, subprocess, sys, pathlib
from deid_harness.vault import new_key

REPO = str(pathlib.Path(__file__).resolve().parents[2] / "src")
CSV = ('record_id,name,nic,phone,bht,dob,admit_date,platelets,ward,notes\n'
       'S001,Nimal Kumara Perera,199012345678,0771234567,1234/26,1990-05-01,2026-10-12,48000,Ward 7,'
       '"Nimal Perera, BHT 1234/26. Day 5 fever. Wife Dilani Perera at bedside."\n')
POL = {"columns": {"name": "id", "nic": "id", "phone": "id", "bht": "id", "dob": "age", "admit_date": "keep",
                   "platelets": "keep", "notes": "text", "ward": "drop"},
       "id_kinds": {"name": "PERSON", "nic": "NIC", "phone": "PHONE", "bht": "BHT"}}


def _cli(tmp, *args):
    env = {**os.environ, "DEID_VAULT_KEY": new_key(), "PYTHONPATH": REPO}
    return env, lambda *a: subprocess.run([sys.executable, "-m", "deid_harness.pseudo_cli", *a], cwd=tmp,
                                          env=env, capture_output=True, text=True)


def test_run_then_verify_prints_counts_only(tmp_path):
    (tmp_path / "c.csv").write_text(CSV, encoding="utf-8"); (tmp_path / "p.json").write_text(json.dumps(POL))
    env, cli = _cli(tmp_path)
    r = cli("run", "--csv", "c.csv", "--policy", "p.json", "--vault", "v.db", "--out", "t.jsonl")
    assert r.returncode == 0, r.stderr
    assert "Nimal" not in r.stdout + r.stderr and "1 records" in r.stdout
    body = (tmp_path / "t.jsonl").read_text(encoding="utf-8")
    for s in ["Nimal", "Perera", "Dilani", "199012345678", "0771234567", "1234/26", "1990-05-01", "Ward 7"]:
        assert s not in body
    assert "[PERSON_" in body and "dob_age_years" in body
    assert cli("verify", "t.jsonl", "--vault", "v.db").returncode == 0


def test_verify_fails_on_planted_identifier(tmp_path):
    (tmp_path / "c.csv").write_text(CSV, encoding="utf-8"); (tmp_path / "p.json").write_text(json.dumps(POL))
    env, cli = _cli(tmp_path)
    assert cli("run", "--csv", "c.csv", "--policy", "p.json", "--vault", "v.db", "--out", "t.jsonl").returncode == 0
    (tmp_path / "t.jsonl").write_text('{"record_id":"S001","notes":"Nimal Kumara Perera said hi"}\n', encoding="utf-8")
    r = cli("verify", "t.jsonl", "--vault", "v.db")
    assert r.returncode == 3 and "Nimal" not in r.stderr


def test_rehydrate_cli_refuses_without_terminal(tmp_path):
    (tmp_path / "a.md").write_text("[PERSON_0001]", encoding="utf-8")
    env = {**os.environ, "DEID_VAULT_KEY": new_key(), "PYTHONPATH": REPO}
    r = subprocess.run([sys.executable, "-m", "deid_harness.rehydrate", "a.md", "--vault", "v.db", "--out", "o.md"],
                       cwd=tmp_path, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    assert r.returncode == 4 and "interactive terminal" in r.stderr and not (tmp_path / "o.md").exists()
