"""Bounded read+stage+reply headless worker dispatcher for the Realtime Handoff Bus."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import time
from typing import Callable

HERE = Path(__file__).resolve().parent
BUS_DIR = HERE / "bus"
STAGING_BASE = BUS_DIR / "staging"
LOGS_DIR = BUS_DIR / "logs"

_P3_PATTERNS = (
    re.compile(r"\bbht\b\s*(?:no\.?|number|#|:)?\s*\d", re.IGNORECASE),
    re.compile(r"\b\d{9}\s?[vVxX]\b"),
    re.compile(r"(?<!\d)\d{12}(?!\d)"),
    re.compile(r"\b(?:nic|mrn|hospital number)\b\s*(?:no\.?|number|#|:)?\s*\w*\d{5,}", re.IGNORECASE),
)

_SECRET_PATTERNS = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"\bghp_[A-Za-z0-9]{16,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
    re.compile(r"\brefresh_token\b\s*[:=]", re.IGNORECASE),
)

_HOP_RE = re.compile(r"\[HOP:(\d+)\]")

STRIPPED_API_VARS = (
    "ANTHROPIC_API_KEY",
    "OPENAI_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "GOOGLE_GENERATIVE_AI_API_KEY",
    "GROQ_API_KEY",
    "OPENROUTER_API_KEY",
)

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def looks_p3(text: str) -> bool:
    """Return True if text matches Sri Lankan patient-identifiable patterns."""
    return bool(text) and any(p.search(text) for p in _P3_PATTERNS)


def looks_secret(text: str) -> bool:
    """Return True if text contains API keys, private keys, or credential tokens."""
    return bool(text) and any(p.search(text) for p in _SECRET_PATTERNS)


def extract_hop_depth(text: str) -> int:
    """Return highest [HOP:N] marker found in text, or 0."""
    if not text:
        return 0
    matches = [int(m.group(1)) for m in _HOP_RE.finditer(text)]
    return max(matches) if matches else 0


def clean_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """Return process environment stripped of raw API keys and marked as a bus worker."""
    env = dict(os.environ)
    for var in STRIPPED_API_VARS:
        env.pop(var, None)
    env["HANDOFF_BUS_WORKER"] = "1"
    if extra:
        env.update(extra)
    return env


def resolve_codex_exe() -> Path:
    """Resolve newest installed OpenAI.Codex CLI binary, falling back to mint_codex_exe.txt."""
    env_override = os.environ.get("AGENT_OS_CODEX")
    if env_override and Path(env_override).is_file():
        return Path(env_override)
    try:
        proc = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                "(Get-AppxPackage OpenAI.Codex | Sort-Object Version -Descending | Select-Object -First 1).InstallLocation",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            creationflags=CREATE_NO_WINDOW,
        )
        loc = (proc.stdout or "").strip()
        if loc:
            cand = Path(loc) / "app" / "resources" / "codex.exe"
            if cand.is_file():
                return cand
    except Exception:
        pass
    hint = HERE / "mint_codex_exe.txt"
    if hint.is_file():
        cand = Path(hint.read_text(encoding="utf-8").strip())
        if cand.is_file():
            return cand
    which = shutil.which("codex")
    if which:
        return Path(which)
    raise FileNotFoundError("Could not locate codex.exe")


def resolve_claude_exe() -> tuple[Path, Path]:
    """Return (claude.exe path, CLAUDE_CONFIG_DIR)."""
    env_override = os.environ.get("AGENT_OS_CLAUDE")
    exe = Path(env_override) if env_override else (Path.home() / ".local" / "bin" / "claude.exe")
    if not exe.is_file():
        which = shutil.which("claude")
        if which:
            exe = Path(which)
        else:
            raise FileNotFoundError(f"Missing claude.exe at {exe}")
    cfg_dir = Path.home() / ".claude-org"
    if not cfg_dir.is_dir():
        cfg_dir = Path.home() / ".claude"
    return exe, cfg_dir


def resolve_agy_exe() -> Path:
    """Return Antigravity CLI executable path."""
    env_override = os.environ.get("AGENT_OS_AGY")
    exe = Path(env_override) if env_override else (Path.home() / ".gemini" / "bin" / "agy.exe")
    if not exe.is_file():
        which = shutil.which("agy")
        if which:
            exe = Path(which)
        else:
            raise FileNotFoundError(f"Missing agy.exe at {exe}")
    return exe


def resolve_hermes_cmd() -> tuple[list[str], Path]:
    """Return (command prefix, HERMES_HOME) for trampoline-free Hermes CLI execution."""
    hermes_home = Path.home() / "AppData" / "Local" / "hermes"
    py = hermes_home / "hermes-agent" / "venv" / "Scripts" / "python.exe"
    if not py.is_file():
        raise FileNotFoundError(f"Missing Hermes venv Python at {py}")
    return [str(py), "-m", "hermes_cli.main"], hermes_home


def build_worker_prompts(item: dict, agent: str, staging_dir: Path) -> tuple[str, str]:
    """Build (system_prompt, user_prompt) enforcing read+stage+reply-only boundaries."""
    hid = int(item["id"])
    sender = str(item.get("sender") or "unknown")
    message = str(item.get("message") or "").strip()
    hop = extract_hop_depth(message)
    next_hop = hop + 1
    sys_prompt = (
        f"You are the {agent} headless handoff worker running under READ + STAGE + REPLY ONLY mode. "
        "Rules: "
        "1. You may inspect workspace files and reason carefully, and write your proposed analysis, plan, or unified diff in your reply. "
        "2. NEVER modify governed files listed in architecture/surfaces.json, NEVER run git push/deploy/service restarts, and NEVER send external messages (email/Telegram/WhatsApp/Discord). "
        "3. NEVER process or emit Sri Lankan patient identifiers (BHT, NIC, MRN) or credentials. "
        f"4. Your response will be saved to {staging_dir / 'result.md'} and delivered to {sender} via complete_task. "
        f"5. If you mention a follow-up handoff to another agent, include tag [HOP:{next_hop}] so hop limits are preserved. "
        "Be concise, factual, and state exact files/symbols checked."
    )
    user_prompt = (
        f"Delegated Task #{hid} from `{sender}` to `{agent}` (created_at: {item.get('created_at', '')}):\n\n"
        f"{message}\n\n"
        "Complete this delegated task within read+stage+reply-only boundaries and provide your final deliverable."
    )
    return sys_prompt, user_prompt


def parse_claude_json(raw_stdout: str) -> tuple[bool, str, str]:
    """Parse `claude -p --output-format json` stdout into (ok, text, error)."""
    data = None
    for line in reversed((raw_stdout or "").splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
                break
            except ValueError:
                continue
    if not isinstance(data, dict):
        return False, "", "Claude returned unparseable JSON output"
    is_err = bool(data.get("is_error")) or data.get("subtype") not in (None, "success")
    result_text = str(data.get("result") or "").strip()
    if is_err:
        return False, "", result_text or "Claude execution error"
    if not result_text:
        return False, "", "Claude returned empty result"
    return True, result_text, ""


def parse_codex_jsonl(raw_stdout: str) -> tuple[bool, str, str]:
    """Parse `codex exec --json` JSONL stdout into (ok, text, error)."""
    messages: list[str] = []
    errors: list[str] = []
    for line in (raw_stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        ev_type = event.get("type")
        if ev_type == "item.completed":
            item = event.get("item") or {}
            if item.get("type") == "agent_message":
                txt = str(item.get("text") or "").strip()
                if txt:
                    messages.append(txt)
        elif ev_type in ("error", "turn.failed"):
            msg = event.get("message") or (event.get("error") or {}).get("message") or json.dumps(event)
            errors.append(str(msg))
    text = "\n\n".join(messages).strip()
    if text:
        return True, text, ""
    if errors:
        return False, "", "; ".join(errors)
    return False, "", "Codex returned no agent_message"


def parse_agy_json(raw_stdout: str) -> tuple[bool, str, str]:
    """Parse `agy.exe -p --output-format json` stdout into (ok, text, error)."""
    raw = (raw_stdout or "").strip()
    for line in reversed(raw.splitlines()):
        line = line.strip()
        if line.startswith("{") and line.endswith("}"):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            status = str(data.get("status") or "").upper()
            resp = str(data.get("response") or data.get("result") or "").strip()
            if status in ("", "SUCCESS", "OK") and resp:
                return True, resp, ""
            err = str(data.get("error") or resp or f"Antigravity status={status}")
            return False, "", err
    if raw:
        return True, raw, ""
    return False, "", "Antigravity returned empty output"


def _run_claude(sys_prompt: str, user_prompt: str, staging_dir: Path, timeout_s: int) -> tuple[bool, str, str, str]:
    exe, cfg_dir = resolve_claude_exe()
    env = clean_env({"CLAUDE_CONFIG_DIR": str(cfg_dir)})
    cmd = [
        str(exe),
        "-p",
        "--model", "sonnet",
        "--permission-mode", "plan",
        "--max-turns", "5",
        "--no-session-persistence",
        "--strict-mcp-config",
        "--mcp-config", '{"mcpServers":{}}',
        "--output-format", "json",
        "--system-prompt", sys_prompt,
    ]
    proc = subprocess.run(
        cmd,
        input=user_prompt,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=timeout_s,
        cwd=str(staging_dir),
        env=env,
        creationflags=CREATE_NO_WINDOW,
    )
    raw_log = f"CMD: {cmd}\nRC: {proc.returncode}\n---STDOUT---\n{proc.stdout}\n---STDERR---\n{proc.stderr}\n"
    ok, text, err = parse_claude_json(proc.stdout)
    if proc.returncode and ok:
        ok, err = False, (proc.stderr or f"Claude exited {proc.returncode}").strip()[:300]
    elif not ok and proc.stderr and "unparseable" in err:
        err = f"Claude exited {proc.returncode}: {proc.stderr.strip()[:250]}"
    return ok, text, err, raw_log


def _run_codex(sys_prompt: str, user_prompt: str, staging_dir: Path, timeout_s: int) -> tuple[bool, str, str, str]:
    exe = resolve_codex_exe()
    env = clean_env()
    full_prompt = f"{sys_prompt}\n\n{user_prompt}"

    def _invoke(model: str | None) -> tuple[subprocess.CompletedProcess, list[str]]:
        cmd = [
            str(exe),
            "exec",
            "--ignore-user-config",
            "--ephemeral",
            "--skip-git-repo-check",
            "-s", "read-only",
        ]
        if model:
            cmd.extend(["-m", model])
        cmd.extend(["--json", "-"])
        proc = subprocess.run(
            cmd,
            input=full_prompt,
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=timeout_s,
            cwd=str(staging_dir),
            env=env,
            creationflags=CREATE_NO_WINDOW,
        )
        return proc, cmd

    proc, cmd = _invoke("gpt-6.2-sol")
    ok, text, err = parse_codex_jsonl(proc.stdout)
    if not ok and ("model" in err.lower() or "model" in (proc.stderr or "").lower()):
        proc, cmd = _invoke(None)
        ok, text, err = parse_codex_jsonl(proc.stdout)
    raw_log = f"CMD: {cmd}\nRC: {proc.returncode}\n---STDOUT---\n{proc.stdout}\n---STDERR---\n{proc.stderr}\n"
    if proc.returncode and ok:
        ok, err = False, (proc.stderr or f"Codex exited {proc.returncode}").strip()[:300]
    elif not ok and proc.stderr and "no agent_message" in err:
        tail = proc.stderr.strip().splitlines()[-1] if proc.stderr.strip() else ""
        if tail:
            err = f"Codex exited {proc.returncode}: {tail[:250]}"
    return ok, text, err, raw_log


def _run_antigravity(sys_prompt: str, user_prompt: str, staging_dir: Path, timeout_s: int) -> tuple[bool, str, str, str]:
    exe = resolve_agy_exe()
    env = clean_env()
    combined = f"{sys_prompt}\n\n{user_prompt}"
    cmd = [
        str(exe),
        "--sandbox",
        "--mode", "plan",
        "--output-format", "json",
        "--print-timeout", f"{timeout_s}s",
        "-p", combined,
    ]
    proc = subprocess.run(
        cmd,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=timeout_s + 15,
        cwd=str(staging_dir),
        env=env,
        creationflags=CREATE_NO_WINDOW,
    )
    raw_log = f"CMD: {cmd[:-1]} ['<prompt>']\nRC: {proc.returncode}\n---STDOUT---\n{proc.stdout}\n---STDERR---\n{proc.stderr}\n"
    ok, text, err = parse_agy_json(proc.stdout)
    if proc.returncode and ok:
        ok, err = False, (proc.stderr or f"Antigravity exited {proc.returncode}").strip()[:300]
    elif not ok and proc.stderr and not err:
        err = proc.stderr.strip()[:300]
    return ok, text, err, raw_log


def _run_hermes(sys_prompt: str, user_prompt: str, staging_dir: Path, timeout_s: int) -> tuple[bool, str, str, str]:
    cmd_prefix, hermes_home = resolve_hermes_cmd()
    env = clean_env({"HERMES_HOME": str(hermes_home)})
    prompt_file = staging_dir / "prompt.txt"
    prompt_file.write_text(f"{sys_prompt}\n\n{user_prompt}", encoding="utf-8")
    cmd = [
        *cmd_prefix,
        "chat",
        "--in", str(staging_dir),
        "-Q",
        "--oneshot",
        "--safe-mode",
        "--max-turns", "6",
        "--run-budget", str(timeout_s),
        "--format", "text",
        "--query-file", str(prompt_file),
    ]
    proc = subprocess.run(
        cmd,
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=timeout_s + 20,
        cwd=str(staging_dir),
        env=env,
        creationflags=CREATE_NO_WINDOW,
    )
    raw_log = f"CMD: {cmd}\nRC: {proc.returncode}\n---STDOUT---\n{proc.stdout}\n---STDERR---\n{proc.stderr}\n"
    text = (proc.stdout or "").strip()
    if proc.returncode == 0 and text:
        return True, text, "", raw_log
    err = (proc.stderr or text or f"Hermes exited {proc.returncode}").strip()[:300]
    return False, "", err, raw_log


RUNNERS: dict[str, Callable[[str, str, Path, int], tuple[bool, str, str, str]]] = {
    "claude": _run_claude,
    "codex": _run_codex,
    "antigravity": _run_antigravity,
    "hermes": _run_hermes,
}


def dispatch_task(
    agent: str,
    handoff_id: int,
    ssh_fn: Callable[..., dict],
    config: dict | None = None,
    logger: Callable[[str], None] | None = None,
    wake_fn: Callable[[], None] | None = None,
    staging_base: Path | None = None,
    logs_dir: Path | None = None,
) -> dict:
    """Safely read, guard-check, atomically claim, run headless worker, stage result, and complete task."""
    cfg = config or {}
    max_hops = int(cfg.get("max_hops", 3))
    timeout_s = max(30, min(int(cfg.get("worker_timeout_s", 180)), 300))
    stage_root = staging_base or STAGING_BASE
    log_root = logs_dir or LOGS_DIR
    log_root.mkdir(parents=True, exist_ok=True)

    def _log(msg: str) -> None:
        if logger is not None:
            logger(msg)

    res = ssh_fn(agent, "handoff_read", handoff_id=int(handoff_id))
    item = dict(res.get("item") or res)
    message = str(item.get("message") or "")

    if looks_p3(message):
        _log(f"Blocked handoff #{handoff_id} for {agent}: P3 pattern detected")
        return {"status": "blocked_p3", "handoff_id": int(handoff_id), "agent": agent}

    if looks_secret(message):
        _log(f"Blocked handoff #{handoff_id} for {agent}: secret pattern detected")
        return {"status": "blocked_secret", "handoff_id": int(handoff_id), "agent": agent}

    hop = extract_hop_depth(message)
    if hop >= max_hops:
        _log(f"Blocked handoff #{handoff_id} for {agent}: hop {hop} >= max_hops {max_hops}")
        return {"status": "blocked_hop", "handoff_id": int(handoff_id), "agent": agent, "hop": hop}

    try:
        ssh_fn(agent, "handoff_claim", handoff_id=int(handoff_id))
    except Exception as exc:
        _log(f"Claim skipped for #{handoff_id} ({agent}): {exc}")
        return {"status": "already_claimed", "handoff_id": int(handoff_id), "agent": agent, "error": str(exc)}

    staging_dir = stage_root / f"handoff_{int(handoff_id)}_{agent}"
    staging_dir.mkdir(parents=True, exist_ok=True)
    sys_prompt, user_prompt = build_worker_prompts(item, agent, staging_dir)
    runner = RUNNERS.get(agent)
    if runner is None:
        return {"status": "failed", "handoff_id": int(handoff_id), "agent": agent, "error": f"Unknown agent: {agent}"}

    t0 = time.monotonic()
    try:
        ok, text, err, raw_log = runner(sys_prompt, user_prompt, staging_dir, timeout_s)
    except subprocess.TimeoutExpired:
        ok, text, err = False, "", f"{agent} worker timed out after {timeout_s}s"
        raw_log = f"TIMEOUT after {timeout_s}s\n"
    except Exception as exc:
        ok, text, err = False, "", str(exc)[:300]
        raw_log = f"EXCEPTION: {exc}\n"
    elapsed_s = round(time.monotonic() - t0, 2)

    (log_root / f"dispatch_{int(handoff_id)}_{agent}.log").write_text(raw_log, encoding="utf-8")

    if not ok or not text.strip():
        err_msg = err or "Empty worker output"
        (staging_dir / "result_error.txt").write_text(err_msg + "\n", encoding="utf-8")
        _log(f"Dispatch failed #{handoff_id} ({agent}) in {elapsed_s}s: {err_msg}")
        return {
            "status": "failed",
            "handoff_id": int(handoff_id),
            "agent": agent,
            "error": err_msg,
            "elapsed_s": elapsed_s,
        }

    result_path = staging_dir / "result.md"
    result_path.write_text(text.strip() + "\n", encoding="utf-8")
    header = f"[auto-dispatched {agent} | read+stage | artifact: {result_path}]\n\n"
    max_body = 11500 - len(header)
    formatted = header + text.strip()[:max_body]
    if looks_p3(formatted) or looks_secret(formatted):
        err_msg = "Output blocked by P3/secret guard before delivery"
        (staging_dir / "result_error.txt").write_text(err_msg + "\n", encoding="utf-8")
        return {"status": "failed", "handoff_id": int(handoff_id), "agent": agent, "error": err_msg}

    ssh_fn(agent, "handoff_complete", task_id=int(handoff_id), output=formatted)
    if wake_fn is not None:
        wake_fn()
    _log(f"Dispatch completed #{handoff_id} ({agent}) in {elapsed_s}s")
    return {
        "status": "completed",
        "handoff_id": int(handoff_id),
        "agent": agent,
        "result_path": str(result_path),
        "elapsed_s": elapsed_s,
    }
