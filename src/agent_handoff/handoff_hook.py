"""Ultra-fast (<20ms) local-cache hook adapter for Antigravity, Claude Code, and Codex."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import sys
import time

HERE = Path(__file__).resolve().parent
BUS_DIR = HERE / "bus"
CACHE_DIR = BUS_DIR / "cache"
SEEN_PATH = BUS_DIR / "hook_seen.json"

PLATFORM_TO_AGENT = {
    "antigravity": "antigravity",
    "gemini": "antigravity",
    "claude": "claude",
    "codex": "codex",
    "hermes": "hermes",
}


def _emit(platform: str, banner: str | None) -> int:
    if platform == "antigravity":
        if not banner:
            sys.stdout.write("{}")
        else:
            payload = {"injectSteps": [{"systemMessage": {"systemMessage": banner}}]}
            sys.stdout.write(json.dumps(payload, ensure_ascii=False))
        return 0
    if banner:
        sys.stdout.write(banner)
    return 0


def _read_stdin_json() -> dict:
    try:
        if sys.stdin is None or sys.stdin.isatty():
            return {}
        raw = sys.stdin.read(65536).strip()
        if not raw:
            return {}
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _load_seen(path: Path, now: float) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}
        cutoff = now - 7 * 86400
        return {k: v for k, v in data.items() if isinstance(v, dict) and float(v.get("ts", 0)) >= cutoff}
    except Exception:
        return {}


def _save_seen(path: Path, data: dict) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


def format_banner(agent: str, cache: dict, max_chars: int = 1200) -> str:
    items = list(cache.get("open_items") or [])
    errs = list(cache.get("recent_dispatch_errors") or [])
    lines = [f"[AGENT-HANDOFF INBOX ({agent}) — {len(items)} open item(s)]"]
    for it in items[:6]:
        preview = str(it.get("preview") or "").strip()
        if len(preview) > 80:
            preview = preview[:77] + "..."
        lines.append(f"- #{it['id']} from {it['sender']} [{it['status']}]: {preview}")
    if len(items) > 6:
        lines.append(f"- ... +{len(items) - 6} more (call list_handoffs)")
    for er in errs[-2:]:
        lines.append(f"- [dispatch error #{er.get('id')}]: {str(er.get('error', ''))[:100]}")
    lines.append(
        "Action: If relevant to owner's current task, call read_handoff(id), claim_handoff(id), or complete_task(id, output) via agent-handoff MCP; otherwise briefly alert owner."
    )
    text = "\n".join(lines)
    if len(text) > max_chars:
        text = text[: max_chars - 3] + "..."
    return text


def run_hook(
    platform: str,
    event_arg: str = "",
    stdin_data: dict | None = None,
    *,
    cache_dir: Path = CACHE_DIR,
    seen_path: Path = SEEN_PATH,
    now: float | None = None,
) -> str | None:
    if os.environ.get("HANDOFF_BUS_WORKER") == "1":
        return None
    agent = PLATFORM_TO_AGENT.get(platform)
    if not agent:
        return None
    cache_file = cache_dir / f"{agent}.json"
    if not cache_file.is_file():
        return None
    try:
        cache = json.loads(cache_file.read_text(encoding="utf-8"))
    except Exception:
        return None

    open_items = list(cache.get("open_items") or [])
    errs = list(cache.get("recent_dispatch_errors") or [])
    if not open_items and not errs:
        return None

    payload = stdin_data if stdin_data is not None else {}
    event = str(payload.get("hookEventName") or payload.get("hook_event_name") or event_arg or "").strip()
    session_id = str(
        payload.get("conversationId")
        or payload.get("session_id")
        or payload.get("thread_id")
        or payload.get("sessionId")
        or "default"
    ).strip() or "default"
    seen_key = f"{platform}:{session_id}"
    fp = str(cache.get("fingerprint") or "") + f"|e{len(errs)}"
    ts = time.time() if now is None else float(now)

    seen = _load_seen(seen_path, ts)
    is_start = event.lower() in ("sessionstart", "startup", "resume")
    prev_fp = (seen.get(seen_key) or {}).get("fp")
    if not is_start and prev_fp == fp:
        return None

    seen[seen_key] = {"fp": fp, "ts": ts}
    _save_seen(seen_path, seen)
    return format_banner(agent, cache)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Realtime Handoff Hook Adapter")
    parser.add_argument("--platform", required=True, choices=sorted(PLATFORM_TO_AGENT))
    parser.add_argument("--event", default="")
    args = parser.parse_args(argv)

    stdin_data = _read_stdin_json()
    banner = run_hook(args.platform, args.event, stdin_data)
    return _emit(args.platform, banner)


if __name__ == "__main__":
    sys.exit(main())
