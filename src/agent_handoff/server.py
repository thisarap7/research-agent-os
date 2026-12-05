"""Fail-closed SSH proxy MCP server backed by Mint canonical handoffs.sqlite3 (P0-E, CHG-20261121-004)."""
import json
import os
from pathlib import Path
import subprocess
import sys

try:
    from mcp.server.fastmcp import FastMCP
except ImportError:  # mcp >= 2.0
    from mcp.server.mcpserver import MCPServer as FastMCP

AGENTS = ("hermes", "claude", "codex", "antigravity")
agent = "antigravity" if sys.argv[1] == "gemini" else sys.argv[1]
if agent not in AGENTS:
    raise SystemExit("Expected hermes, claude, codex, antigravity or gemini")

mcp = FastMCP("agent-handoff")
WAKE_FLAG = Path(__file__).resolve().parent / "bus" / "wake.flag"


def _touch_bus_wake() -> None:
    """Wake local realtime handoff bus immediately after a write MCP call."""
    try:
        WAKE_FLAG.parent.mkdir(parents=True, exist_ok=True)
        WAKE_FLAG.write_text("wake", encoding="utf-8")
    except OSError:
        pass


def ssh_mint_intake(action: str, **fields) -> dict:
    """Invoke worker mcp_intake using per-agent forced-command key; fail closed if unreachable."""
    from ssh_config import resolve_ssh_executable, resolve_ssh_key, resolve_ssh_target

    key_path = resolve_ssh_key(agent)
    if not key_path.is_file():
        raise RuntimeError(f"Missing per-agent SSH key: {key_path}")
    target = resolve_ssh_target()
    windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    runtime = dict(
        os.environ,
        SystemRoot=str(windows),
        WINDIR=str(windows),
        ProgramData=os.environ.get("ProgramData", r"C:\ProgramData"),
    )
    ssh_exe = resolve_ssh_executable()
    args = [
        ssh_exe,
        "-T",
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes",
        "-o", "IdentitiesOnly=yes",
        "-o", "ConnectTimeout=15",
        "-o", "ServerAliveInterval=5",
        "-o", "ServerAliveCountMax=3",
        "-i", str(key_path),
        target,
        "mcp_intake",
    ]
    result = subprocess.run(
        args,
        input=json.dumps(dict(action=action, **fields)),
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=35,
        env=runtime,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if result.returncode:
        err = (result.stderr or "").strip()[-300:]
        raise RuntimeError(err or f"Mint mailbox unreachable (SSH exit {result.returncode})")
    return json.loads(result.stdout)


@mcp.tool()
def send_handoff(recipient: str, message: str, reply_to: int | None = None, fallback: str = "prep") -> int:
    """Save a handoff or reply on the Mint canonical mailbox. Does not start an agent."""
    res = ssh_mint_intake("handoff_send", recipient=recipient, message=message, reply_to=reply_to, fallback=fallback, task=False)
    _touch_bus_wake()
    return int(res["id"])


@mcp.tool()
def list_handoffs(after_id: int = 0, limit: int = 20) -> list[dict]:
    """List incoming handoffs after a known ID, oldest first (includes prepared:mint status & prep_artifact)."""
    res = ssh_mint_intake("handoff_list", after_id=after_id, limit=limit)
    return list(res["items"])


@mcp.tool()
def read_handoff(handoff_id: int) -> dict:
    """Read a full handoff sent by or addressed to this agent."""
    res = ssh_mint_intake("handoff_read", handoff_id=handoff_id)
    return dict(res["item"])


@mcp.tool()
def claim_handoff(handoff_id: int) -> dict:
    """Claim a new or Mint-prepared handoff before continuing work on Windows."""
    res = ssh_mint_intake("handoff_claim", handoff_id=handoff_id)
    _touch_bus_wake()
    return dict(res["item"])


@mcp.tool()
def delegate_task(recipient: str, instructions: str, fallback: str = "prep") -> int:
    """Assign a task to another agent's inbox and return its tracking ID."""
    res = ssh_mint_intake("handoff_send", recipient=recipient, message=instructions, fallback=fallback, task=True)
    _touch_bus_wake()
    return int(res["id"])


@mcp.tool()
def complete_task(task_id: int, output: str) -> dict:
    """Mark an assigned or prepared task done and deliver its output to the sender."""
    res = ssh_mint_intake("handoff_complete", task_id=task_id, output=output)
    _touch_bus_wake()
    return res


from file_sources import list_files, read_file, search_files

mcp.tool()(list_files)
mcp.tool()(search_files)
mcp.tool()(read_file)

import mint_jobs
mint_jobs.register(mcp, agent)

import banda_memory


@mcp.tool()
def memory_search(query: str, sources: str = "", limit: int = 8) -> dict:
    """Search unified Banda OS memory (Callosum, Obsidian Work/Hermes, brain, holographic facts) with zero lock."""
    src_list = [s.strip() for s in sources.split(",") if s.strip()] if sources else None
    return banda_memory.search_memory(query, sources=src_list, limit=limit)


@mcp.tool()
def memory_get(ref: str, max_chars: int = 8000) -> dict:
    """Read a single memory page or fact by gbrain://page/<slug>, fact:<id>, callosum:<rel>, or notes:<rel>."""
    return banda_memory.get_memory_page(ref, max_chars=max_chars)


@mcp.tool()
def memory_briefs() -> list[dict]:
    """List P3-safe cross-agent job briefs in OneDrive/callosum/Agent_Briefs/."""
    return banda_memory.list_briefs()


@mcp.tool()
def memory_decisions() -> list[dict]:
    """List architectural decision records in OneDrive/callosum/Decisions/."""
    return banda_memory.list_decisions()


@mcp.tool()
def format_pointer_handoff(
    job_id: str,
    to_agent: str,
    brief_note: str,
    platform_lock: str = "windows",
    gbrain_refs: list[str] | None = None,
    codegraph_entry: str = "",
    gate_level: str = "L1",
    summary: str = "",
) -> dict:
    """Build and validate a pointer-only handoff payload linking brief_note, gbrain_refs, and codegraph_entry."""
    return banda_memory.build_pointer_handoff(
        job_id=job_id,
        from_agent=agent,
        to_agent=to_agent,
        brief_note=brief_note,
        platform_lock=platform_lock,
        gbrain_refs=gbrain_refs,
        codegraph_entry=codegraph_entry,
        gate_level=gate_level,
        summary=summary,
    )


if __name__ == "__main__":
    mcp.run(transport="stdio")
