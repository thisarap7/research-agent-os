import json
import os
from pathlib import Path
import subprocess


def register(mcp, agent, *, build_only=False):
    def call(action, **fields):
        from ssh_config import resolve_ssh_executable, resolve_ssh_key, resolve_ssh_target

        windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        runtime = dict(
            os.environ,
            SystemRoot=str(windows),
            WINDIR=str(windows),
            ProgramData=os.environ.get("ProgramData", r"C:\ProgramData"),
        )
        key_path = resolve_ssh_key(agent)
        if not key_path.is_file():
            raise RuntimeError(f"Missing per-agent SSH key: {key_path}")
        args = [
            resolve_ssh_executable(),
            "-T",
            "-o", "BatchMode=yes",
            "-o", "StrictHostKeyChecking=yes",
            "-o", "IdentitiesOnly=yes",
            "-o", "ConnectTimeout=8",
            "-i", str(key_path),
            resolve_ssh_target(),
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
            raise ValueError(result.stderr.strip()[-300:] or f"SSH exit {result.returncode}")
        return json.loads(result.stdout)

    def submit_mint_job(target: str, instructions: str, request_id: str) -> dict:
        """Delegate to the always-on Mint queue. Use vault, hermes, claude, codex, or actions. Reuse request_id on retry."""
        return call("submit", target=target, instructions=instructions, request_id=request_id)

    @mcp.tool()
    def mint_job_status(job_id: str) -> dict:
        """Read your own Mint job's status and stored result."""
        return call("status", job_id=job_id)

    if not build_only:
        mcp.tool()(submit_mint_job)

    @mcp.tool()
    def run_named_task(name: str, request_id: str) -> dict:
        """Run a registered local command on Mint without a model. Use list to discover names. Reuse the ID for a retry."""
        return call("submit", target="build", instructions=name, request_id=request_id)
