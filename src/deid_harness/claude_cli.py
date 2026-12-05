"""ModelFn backed by the Claude Code CLI (`claude -p`) on a subscription login instead of an API key.

SYNTHETIC-DATA TESTING ONLY. A consumer subscription has different retention/training terms from a zero-retention
API org, and this path emulates tool use with a JSON text protocol (it does NOT exercise `claude_model()` or native
tool_use blocks). Real patient data needs the API route plus institutional IRB / ethics and data-governance approval.

Safety properties (all enforced here, fail closed):
- The CLI is started with every built-in tool disabled (`--tools ""`), no settings/MCP/skills, no session saved, and an
  EMPTY temporary working directory, so the model has no file or shell access and nothing to read from disk.
- Only (system, messages, tools) is sent - the exact payload agent.py already gated. Nothing else is added except the
  fixed protocol text below. The prompt goes via stdin (not argv).
- The reply must be one JSON object; anything else, any extra turn, any permission denial, or any non-zero exit
  raises AgentError. No re-identification happens here.
"""
from __future__ import annotations
import json, os, re, shutil, subprocess, tempfile

PROTOCOL = (
    "You are the reasoning step of an agent. You have NO tools of your own. The agent's tools are listed under TOOLS; "
    "you can request one by replying, and the agent will run it and show you the result in the next turn.\n"
    "Reply with EXACTLY ONE JSON object and nothing else (no prose, no code fences):\n"
    '  {"action":"tool_use","name":"<tool name>","input":{...}}   to call a tool, or\n'
    '  {"action":"final","text":"<final analysis as plain text>"}   when finished.\n'
    "Follow the SYSTEM instructions. Copy tokens such as [PERSON_0001] exactly.")

_FIXED_SYSTEM = "You are a JSON-only reasoning component. Obey the protocol in the user message exactly."


def _render(system: str, messages: list[dict], tools: list[dict]) -> str:
    parts = [PROTOCOL, "\n=== SYSTEM ===\n" + system, "\n=== TOOLS ===\n" + json.dumps(tools, ensure_ascii=False),
             "\n=== CONVERSATION ==="]
    for m in messages:
        c = m["content"]
        if isinstance(c, str):
            parts.append(f"[{m['role'].upper()}]\n{c}")
            continue
        for b in c:
            t = b.get("type")
            if t == "text":
                parts.append(f"[{m['role'].upper()}]\n{b.get('text', '')}")
            elif t == "tool_use":
                parts.append("[ASSISTANT TOOL REQUEST]\n" + json.dumps(
                    {"action": "tool_use", "name": b["name"], "input": b.get("input", {})}, ensure_ascii=False))
            elif t == "tool_result":
                parts.append(f"[TOOL RESULT for {b['tool_use_id']}]\n{b['content']}")
    parts.append("\n=== YOUR REPLY (one JSON object) ===")
    return "\n".join(parts)


def _parse(text: str) -> dict:
    s = text.strip()
    s = re.sub(r"^```(?:json)?\s*|\s*```$", "", s)
    try:
        obj, end = json.JSONDecoder().raw_decode(s[s.index("{"):])
    except (ValueError, json.JSONDecodeError) as e:
        raise _err(f"reply is not a JSON object: {e}") from e
    return obj


def _err(msg: str) -> Exception:
    from .agent import AgentError          # late import: agent.py imports this module's callers
    return AgentError(msg)


def claude_cli_model(model: str | None = None, timeout: int = 180, exe: str | None = None):
    exe = exe or shutil.which("claude")
    if not exe:
        raise _err("`claude` CLI not found on PATH (install Claude Code and run `claude` once to log in)")
    base = [exe, "-p", "--tools", "", "--setting-sources", "", "--strict-mcp-config", "--disable-slash-commands",
            "--no-session-persistence", "--output-format", "json", "--system-prompt", _FIXED_SYSTEM]
    model = model or os.environ.get("DEID_LLM_MODEL")
    if model:
        base += ["--model", model]
    counter = {"n": 0}

    def call(system, messages, tools):
        counter["n"] += 1
        prompt = _render(system, messages, tools)
        with tempfile.TemporaryDirectory() as empty:             # empty cwd: nothing on disk to read
            try:
                p = subprocess.run(base, input=prompt.encode("utf-8"), capture_output=True, cwd=empty, timeout=timeout)
            except subprocess.TimeoutExpired as e:
                raise _err(f"claude CLI timed out after {timeout}s") from e
        if p.returncode != 0:
            raise _err(f"claude CLI exit {p.returncode}: {p.stderr.decode('utf-8', 'replace')[:300]}")
        try:
            out = json.loads(p.stdout.decode("utf-8"))
        except json.JSONDecodeError as e:
            raise _err("claude CLI did not return JSON") from e
        if out.get("is_error"):
            raise _err(f"claude CLI error: {str(out.get('result'))[:300]}")
        if out.get("permission_denials"):
            raise _err("claude CLI attempted a tool call (blocked); aborting")
        if out.get("num_turns", 1) != 1:
            raise _err(f"claude CLI used {out.get('num_turns')} turns; tools must be disabled - aborting")
        obj = _parse(out.get("result", ""))
        if obj.get("action") == "tool_use" and isinstance(obj.get("name"), str):
            inp = obj.get("input") or {}
            if not isinstance(inp, dict):
                raise _err("tool input is not an object")
            return {"content": [{"type": "tool_use", "id": f"cli_{counter['n']}", "name": obj["name"], "input": inp}]}
        if obj.get("action") == "final" and isinstance(obj.get("text"), str):
            return {"content": [{"type": "text", "text": obj["text"]}]}
        raise _err("reply JSON has no valid action")
    return call
