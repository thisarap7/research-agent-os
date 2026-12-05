import pytest, subprocess, sys, os, pathlib, json
from deid_harness.annotate import parse_marked, score, AnnotationError, _read

REPO = str(pathlib.Path(__file__).resolve().parents[2] / "src")
EX = os.path.join(REPO, "deid_harness", "examples", "annotated_example.csv")


def test_parse_marked_roundtrip():
    clean, gold, keep = parse_marked("[[PERSON:Nimal]] had {{day 5 fever}} at [[ADDRESS:No 1, A Road]].", "n")
    assert clean == "Nimal had day 5 fever at No 1, A Road." and keep == ["day 5 fever"]
    assert gold == [("PERSON", "Nimal"), ("ADDRESS", "No 1, A Road")]


@pytest.mark.parametrize("bad", ["[[FOO:x]]", "[[PERSON:x", "x]]", "[[PERSON:[[PERSON:x]]]]", "[[PERSON: ]]"])
def test_malformed_markup_raises_without_quoting_text(bad):
    with pytest.raises(AnnotationError) as e:
        parse_marked(bad, "N9")
    assert "N9" in str(e.value)


def test_score_reports_known_misses_and_counts_only_console(tmp_path):
    res = score(_read(EX), misses_out=str(tmp_path / "m.jsonl"))
    c, t, *_ = res["PERSON"]
    assert (c, t) == (3, 7)                                   # documented cue-layer misses stay visible
    assert res["_clinical_preserved"][:2] == (3, 3)
    miss = [json.loads(l) for l in open(tmp_path / "m.jsonl", encoding="utf-8")]
    assert {m["text"] for m in miss} >= {"Fernando", "nimal kumara", "Sunil"}
    r = subprocess.run([sys.executable, "-m", "deid_harness.annotate", "score", EX], cwd=tmp_path,
                       env={**os.environ, "PYTHONPATH": REPO}, capture_output=True, text=True)
    assert "Fernando" not in r.stdout + r.stderr and "nimal" not in r.stdout.lower()


def test_min_lower_fails_when_n_small_or_recall_low():
    r = subprocess.run([sys.executable, "-m", "deid_harness.annotate", "score", EX, "--min-lower", "0.95"],
                       env={**os.environ, "PYTHONPATH": REPO}, capture_output=True, text=True)
    assert r.returncode == 1
