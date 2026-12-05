import json, os, pytest
from unittest import mock
from deid_harness import ner
from deid_harness.eval import evaluate


def test_cue_detector_basics():
    t = "Mrs Kumara brought him. Guardian: Sunil Fernando. Lives at No. 12, Temple Lane, Kandy. Dengue NS1 positive."
    got = {x for _, x in ner.cue_detector(t)}
    assert {"Kumara", "Sunil Fernando"} <= got and any("Temple Lane" in g for g in got)
    assert not any("Dengue" in g for g in got)           # clinical words never flagged


def test_synthetic_recall_floor():
    # CIRCULAR: templates and rules were written together. Regression guard only, not a recall estimate.
    r = evaluate(300)
    assert r["PERSON"][0] / r["PERSON"][1] >= 0.99
    assert r["_clinical_preserved"][0] / r["_clinical_preserved"][1] >= 0.99


@pytest.mark.parametrize("text,missed", [
    ("The Fernando family were present.", "Fernando"),          # bare surname, no cue
    ("Brought by nimal kumara, a neighbour.", "nimal kumara"),   # lower-case name
    ("Patient's aiya Sunil came.", "Sunil"),                    # kinship term outside cue list
    ("රංජන් පෙරේරා ඇතුළත් කළා", "රංජන්"),                     # Sinhala script
])
def test_known_cue_layer_misses_documented(text, missed):
    """Documents what the rule layer does NOT catch -> why the Ollama layer + real-note recall check are mandatory."""
    assert missed not in {x for _, x in ner.cue_detector(text)}


def test_ollama_loopback_guard():
    with pytest.raises(RuntimeError):
        ner.ollama_detector(url="http://198.51.100.5:11434")


def _fake(content):
    class R:
        def __enter__(s): return s
        def __exit__(s, *a): return False
        def read(s): return json.dumps({"message": {"content": json.dumps(content)}}).encode()
    return R()


def test_ollama_spans_verified_against_input():
    text = "The Fernando family were present with Dengue."
    ents = {"entities": [{"kind": "PERSON", "text": "Fernando"},
                         {"kind": "PERSON", "text": "Hallucinated Name"},     # not in text -> dropped
                         {"kind": "PERSON", "text": "Dengue"},                 # clinical stop -> dropped
                         {"kind": "ORG", "text": "Fernando"}]}                 # bad kind -> dropped
    with mock.patch("urllib.request.urlopen", return_value=_fake(ents)):
        assert ner.ollama_detector()(text) == [("PERSON", "Fernando")]


def test_ollama_fails_closed():
    with mock.patch("urllib.request.urlopen", side_effect=OSError("down")):
        with pytest.raises(RuntimeError):
            ner.ollama_detector()("anything")
