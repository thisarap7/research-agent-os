import json, subprocess, pytest
from deid_harness import claude_cli
from deid_harness.agent import AgentError, TOOLS


def _fake(monkeypatch, result, **extra):
    seen = {}
    def run(args, input=None, capture_output=None, cwd=None, timeout=None):
        seen.update(args=args, input=input, cwd=cwd)
        body = {"result": result, "num_turns": 1, "is_error": False, "permission_denials": [], **extra}
        return subprocess.CompletedProcess(args, 0, json.dumps(body).encode(), b"")
    monkeypatch.setattr(claude_cli.subprocess, "run", run)
    return seen


def test_tool_use_and_flags_and_stdin_payload(monkeypatch):
    seen = _fake(monkeypatch, '```json\n{"action":"tool_use","name":"get_case","input":{"id":"S001"}}\n```')
    m = claude_cli.claude_cli_model(exe="claude")
    r = m("SYS", [{"role": "user", "content": "hello [PERSON_0001]"}], TOOLS)
    assert r["content"][0]["type"] == "tool_use" and r["content"][0]["input"] == {"id": "S001"}
    a = seen["args"]; assert a[a.index("--tools") + 1] == "" and "--strict-mcp-config" in a
    assert "[PERSON_0001]" in seen["input"].decode() and "[PERSON_0001]" not in " ".join(a)   # payload via stdin only


def test_final_text(monkeypatch):
    _fake(monkeypatch, '{"action":"final","text":"S001 [PERSON_0001] is sicker."}')
    r = claude_cli.claude_cli_model(exe="claude")("S", [{"role": "user", "content": "x"}], TOOLS)
    assert r["content"][0]["text"].startswith("S001")


@pytest.mark.parametrize("kw", [{"num_turns": 3}, {"permission_denials": [{"tool": "Read"}]}, {"is_error": True}])
def test_fails_closed_on_tool_use_or_error(monkeypatch, kw):
    _fake(monkeypatch, '{"action":"final","text":"x"}', **kw)
    with pytest.raises(AgentError):
        claude_cli.claude_cli_model(exe="claude")("S", [{"role": "user", "content": "x"}], TOOLS)


def test_non_json_reply_rejected(monkeypatch):
    _fake(monkeypatch, "Sure! Here is my analysis.")
    with pytest.raises(AgentError):
        claude_cli.claude_cli_model(exe="claude")("S", [{"role": "user", "content": "x"}], TOOLS)
