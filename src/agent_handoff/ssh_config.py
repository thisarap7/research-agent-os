"""Environment-parameterized SSH and worker endpoint configuration."""
from __future__ import annotations

import os
from pathlib import Path
import shutil


def resolve_ssh_target() -> str:
    """Return the configured SSH worker target (`user@host`) or raise if unset."""
    target = os.environ.get("AGENT_OS_SSH_TARGET", "").strip()
    if not target:
        raise RuntimeError(
            "AGENT_OS_SSH_TARGET is not set (example: worker@worker-host)"
        )
    return target


def resolve_ssh_key(agent: str) -> Path:
    """Return the SSH identity key path for `agent`."""
    override = os.environ.get("AGENT_OS_SSH_KEY", "").strip()
    if override:
        return Path(override).expanduser()
    return Path.home() / ".ssh" / "agent-os" / f"id_ed25519_{agent}"


def resolve_ssh_executable() -> str:
    """Return the platform SSH binary path."""
    if os.name == "nt":
        windows = Path(os.environ.get("SystemRoot", r"C:\Windows"))
        win_ssh = windows / "System32" / "OpenSSH" / "ssh.exe"
        if win_ssh.is_file():
            return str(win_ssh)
    return shutil.which("ssh") or "ssh"


def resolve_worker_health_url() -> str:
    """Return optional worker health URL from `AGENT_OS_WORKER_HEALTH_URL`."""
    return os.environ.get("AGENT_OS_WORKER_HEALTH_URL", "").strip()
