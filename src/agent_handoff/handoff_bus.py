"""Local Windows Realtime Handoff Bus daemon & CLI backed by Mint canonical mailbox."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from typing import Callable

from handoff_dispatch import dispatch_task
from handoff_vault_bridge import write_completed_handoff_note

HERE = Path(__file__).resolve().parent
BUS_DIR = HERE / "bus"
CACHE_DIR = BUS_DIR / "cache"
LOGS_DIR = BUS_DIR / "logs"
STATE_PATH = BUS_DIR / "state.json"
PID_PATH = BUS_DIR / "bus.pid"
WAKE_FLAG = BUS_DIR / "wake.flag"
STOP_FLAG = BUS_DIR / "stop.flag"
CONFIG_PATH = BUS_DIR / "config.json"

AGENTS = ("antigravity", "claude", "codex", "hermes")
CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

DEFAULT_CONFIG = {
    "poll_interval_s": 60.0,
    "poll_stagger_s": 1.0,
    "full_refresh_s": 60.0,
    "auto_dispatch_enabled": False,
    "dispatch_grace_s": 15.0,
    "daily_dispatch_cap": 20,
    "max_hops": 3,
    "worker_timeout_s": 180,
    "baseline_display_cutoff": 44,
    "notifications_enabled": True,
    "vault_bridge_enabled": True,
    "vault_work_dir": str(Path.home() / "Obsidian" / "notes" / "Work"),
}


def load_config(path: Path | None = None) -> dict:
    cfg = dict(DEFAULT_CONFIG)
    p = path or CONFIG_PATH
    if p.is_file():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception:
            pass
    return cfg


def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{time.time_ns()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def atomic_write_json(path: Path, data: object) -> None:
    atomic_write_text(path, json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def touch_wake(wake_flag: Path = WAKE_FLAG) -> None:
    try:
        wake_flag.parent.mkdir(parents=True, exist_ok=True)
        wake_flag.write_text(str(time.time()), encoding="utf-8")
    except OSError:
        pass


def parse_created_ts(raw: str) -> float:
    text = (raw or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc).timestamp()
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(text)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return 0.0


def ssh_mint_intake(agent: str, action: str, **fields) -> dict:
    """Call worker mcp_intake via per-agent forced-command SSH key."""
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
        "-o", "ConnectTimeout=10",
        "-o", "ServerAliveInterval=5",
        "-o", "ServerAliveCountMax=2",
        "-i", str(key_path),
        target,
        "mcp_intake",
    ]
    payload = json.dumps(dict(action=action, **fields))
    last_err = ""
    for attempt in range(2):
        result = subprocess.run(
            args,
            input=payload,
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=30,
            env=runtime,
            creationflags=CREATE_NO_WINDOW,
        )
        if result.returncode == 0:
            return json.loads(result.stdout)
        last_err = (result.stderr or "").strip()[-300:]
        if attempt == 0 and result.returncode == 255:
            time.sleep(0.4)
            continue
        break
    raise RuntimeError(last_err or "Mint mailbox unreachable (SSH failed)")


def fetch_paginated_handoffs(
    agent: str,
    ssh_fn: Callable[..., dict],
    *,
    start_after_id: int = 0,
    page_limit: int = 50,
) -> list[dict]:
    """Fetch all handoffs after `start_after_id`, paginating safely past limit=50."""
    collected: list[dict] = []
    cursor = max(0, int(start_after_id))
    while True:
        res = ssh_fn(agent, "handoff_list", after_id=cursor, limit=page_limit)
        items = list(res.get("items") or [])
        if not items:
            break
        collected.extend(items)
        last_id = int(items[-1]["id"])
        if len(items) < page_limit or last_id <= cursor:
            break
        cursor = last_id
    return collected


def compute_fingerprint(open_items: list[dict]) -> str:
    pairs = sorted((int(i["id"]), str(i.get("status") or "")) for i in open_items)
    payload = json.dumps(pairs, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _normalize_item(raw: dict) -> dict:
    status = str(raw.get("status") or "new")
    is_task = status == "assigned" or (
        status.startswith("claimed:") or status in ("prepared:mint", "review", "failed")
    )
    return {
        "id": int(raw["id"]),
        "sender": str(raw.get("sender") or ""),
        "status": status,
        "reply_to": raw.get("reply_to"),
        "created_at": str(raw.get("created_at") or ""),
        "preview": str(raw.get("preview") or "").replace("\r", " ").replace("\n", " ")[:160],
        "is_task": is_task,
        "prep_artifact": str(raw.get("prep_artifact") or ""),
        "remaining": str(raw.get("remaining") or ""),
    }


def poll_agent_inbox(
    agent: str,
    ssh_fn: Callable[..., dict],
    prev_cache: dict | None,
    *,
    full_refresh: bool = False,
    baseline_display_cutoff: int = 44,
    recent_errors: list[dict] | None = None,
) -> dict:
    """Poll one agent's inbox from Mint, preserving open items cleanly across fast ticks."""
    prev_open = list((prev_cache or {}).get("open_items") or [])
    prev_max_id = int((prev_cache or {}).get("max_id") or 0)
    prev_baseline_new = int((prev_cache or {}).get("baseline_new_count") or 0)

    if full_refresh or prev_cache is None or not prev_cache.get("mint_ok"):
        start_after = 0
        merged_by_id: dict[int, dict] = {}
        baseline_new_count = 0
        is_full = True
    else:
        open_ids = [int(x["id"]) for x in prev_open]
        start_after = max(0, min(open_ids) - 1) if open_ids else prev_max_id
        merged_by_id = {int(x["id"]): x for x in prev_open if int(x["id"]) <= start_after}
        baseline_new_count = prev_baseline_new
        is_full = False

    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    try:
        rows = fetch_paginated_handoffs(agent, ssh_fn, start_after_id=start_after, page_limit=50)
    except Exception as exc:
        err_str = str(exc)[:300]
        base = dict(prev_cache or {})
        base.update(
            {
                "agent": agent,
                "updated_at": now_iso,
                "mint_ok": False,
                "error": err_str,
                "open_items": prev_open,
                "baseline_new_count": prev_baseline_new,
                "max_id": prev_max_id,
                "recent_dispatch_errors": list(recent_errors or []),
                "fingerprint": base.get("fingerprint") or compute_fingerprint(prev_open),
            }
        )
        return base

    max_id = prev_max_id
    recent_done_ids: list[int] = []
    for raw in rows:
        hid = int(raw["id"])
        if hid > max_id:
            max_id = hid
        status = str(raw.get("status") or "new")
        if status == "done":
            merged_by_id.pop(hid, None)
            if hid > baseline_display_cutoff:
                recent_done_ids.append(hid)
            continue
        if status == "new" and hid <= baseline_display_cutoff:
            if is_full:
                baseline_new_count += 1
            merged_by_id.pop(hid, None)
            continue
        merged_by_id[hid] = _normalize_item(raw)

    open_items = [merged_by_id[k] for k in sorted(merged_by_id)]
    return {
        "agent": agent,
        "updated_at": now_iso,
        "mint_ok": True,
        "error": "",
        "max_id": max_id,
        "baseline_new_count": baseline_new_count,
        "open_items": open_items,
        "recent_done_ids": sorted(set(recent_done_ids)),
        "recent_dispatch_errors": list(recent_errors or []),
        "fingerprint": compute_fingerprint(open_items),
    }


def write_inbox_summary(cache_dir: Path, caches: dict[str, dict]) -> None:
    lines = [
        "# Banda OS Realtime Handoff Inbox Summary",
        "",
        f"Updated: `{datetime.now(timezone.utc).isoformat(timespec='seconds')}`",
        "",
    ]
    for agent in AGENTS:
        c = caches.get(agent) or {}
        items = c.get("open_items") or []
        mint_status = "ok" if c.get("mint_ok") else f"offline ({c.get('error', '')})"
        lines.append(f"## {agent} ({len(items)} open | mint: {mint_status})")
        if not items:
            lines.append("- None")
        else:
            for it in items:
                lines.append(
                    f"- `#{it['id']}` from `{it['sender']}` [`{it['status']}`] ({it['created_at']}): {it['preview']}"
                )
        lines.append("")
    atomic_write_text(cache_dir / "INBOX_SUMMARY.md", "\n".join(lines))


def send_desktop_toast(title: str, body: str) -> None:
    """Best-effort non-blocking Windows desktop notification."""
    try:
        t = title.replace("'", " ")[:80]
        b = body.replace("'", " ").replace("\n", " ")[:180]
        ps = (
            "Add-Type -AssemblyName System.Windows.Forms; "
            "$n = New-Object System.Windows.Forms.NotifyIcon; "
            "$n.Icon = [System.Drawing.SystemIcons]::Information; "
            "$n.BalloonTipTitle = '" + t + "'; "
            "$n.BalloonTipText = '" + b + "'; "
            "$n.Visible = $true; $n.ShowBalloonTip(5000); Start-Sleep -Milliseconds 5200; $n.Dispose()"
        )
        subprocess.Popen(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden", "-Command", ps],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )
    except Exception:
        pass


class HandoffBus:
    """Coordinator for Mint polling, cache persistence, notifications, and task dispatch."""

    def __init__(
        self,
        bus_dir: Path = BUS_DIR,
        ssh_fn: Callable[..., dict] = ssh_mint_intake,
        config: dict | None = None,
        dispatch_fn: Callable[..., dict] = dispatch_task,
        toast_fn: Callable[[str, str], None] = send_desktop_toast,
    ) -> None:
        self.bus_dir = Path(bus_dir)
        self.cache_dir = self.bus_dir / "cache"
        self.logs_dir = self.bus_dir / "logs"
        self.staging_dir = self.bus_dir / "staging"
        self.state_path = self.bus_dir / "state.json"
        self.wake_flag = self.bus_dir / "wake.flag"
        self.stop_flag = self.bus_dir / "stop.flag"
        self.pid_path = self.bus_dir / "bus.pid"
        self.ssh_fn = ssh_fn
        self.dispatch_fn = dispatch_fn
        self.toast_fn = toast_fn
        self.config = config if config is not None else load_config(self.bus_dir / "config.json")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.logs_dir.mkdir(parents=True, exist_ok=True)
        self.staging_dir.mkdir(parents=True, exist_ok=True)
        self._state_lock = threading.Lock()
        self._agent_locks = {a: threading.Lock() for a in AGENTS}
        self._in_flight: set[int] = set()
        self._executor = ThreadPoolExecutor(max_workers=2)
        self._last_full_refresh = 0.0
        self.state = self._load_state()

    def _log(self, msg: str) -> None:
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] {msg}\n"
        try:
            with (self.logs_dir / "bus.log").open("a", encoding="utf-8") as fh:
                fh.write(line)
        except OSError:
            pass

    def _load_state(self) -> dict:
        if self.state_path.is_file():
            try:
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    data.setdefault("notified_ids", [])
                    data.setdefault("dispatched_ids", [])
                    data.setdefault("blocked_ids", {})
                    data.setdefault("daily_dispatch_counts", {})
                    data.setdefault("recent_dispatch_errors", {})
                    data.setdefault("vault_bridged_ids", [])
                    data.setdefault("min_vault_bridge_id", None)
                    return data
            except Exception:
                pass
        return {
            "initialized": False,
            "min_auto_dispatch_id": None,
            "min_vault_bridge_id": None,
            "notified_ids": [],
            "dispatched_ids": [],
            "vault_bridged_ids": [],
            "blocked_ids": {},
            "daily_dispatch_counts": {},
            "recent_dispatch_errors": {},
            "last_poll_at": None,
            "mint_ok": False,
        }

    def _save_state(self) -> None:
        atomic_write_json(self.state_path, self.state)

    def _load_cache(self, agent: str) -> dict | None:
        p = self.cache_dir / f"{agent}.json"
        if not p.is_file():
            return None
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            return None

    def poll_once(self, *, allow_dispatch: bool = True, now: float | None = None) -> dict[str, dict]:
        ts = time.time() if now is None else float(now)
        full_refresh_s = float(self.config.get("full_refresh_s", 60.0))
        do_full = (ts - self._last_full_refresh) >= full_refresh_s
        cutoff = int(self.config.get("baseline_display_cutoff", 44))

        prev_caches = {a: self._load_cache(a) for a in AGENTS}
        with self._state_lock:
            recent_errs = dict(self.state.get("recent_dispatch_errors") or {})

        stagger_s = max(0.0, float(self.config.get("poll_stagger_s", 1.0)))
        caches: dict[str, dict] = {}
        for idx, a in enumerate(AGENTS):
            if idx > 0 and stagger_s > 0 and not self.stop_flag.exists():
                time.sleep(stagger_s)
            caches[a] = poll_agent_inbox(
                a,
                self.ssh_fn,
                prev_caches[a],
                full_refresh=do_full,
                baseline_display_cutoff=cutoff,
                recent_errors=recent_errs.get(a, []),
            )

        if do_full and any(c.get("mint_ok") for c in caches.values()):
            self._last_full_refresh = ts

        for a, c in caches.items():
            atomic_write_json(self.cache_dir / f"{a}.json", c)
        write_inbox_summary(self.cache_dir, caches)

        observed_max = max((int(c.get("max_id") or 0) for c in caches.values()), default=0)
        any_mint_ok = any(c.get("mint_ok") for c in caches.values())
        to_notify: list[tuple[str, dict]] = []
        to_dispatch: list[tuple[str, dict]] = []
        to_vault_bridge: list[tuple[str, int]] = []

        with self._state_lock:
            if not self.state.get("initialized") or self.state.get("min_auto_dispatch_id") is None:
                if any_mint_ok:
                    self.state["min_auto_dispatch_id"] = observed_max
                    self.state["initialized"] = True
                    for c in caches.values():
                        for it in c.get("open_items") or []:
                            if int(it["id"]) not in self.state["notified_ids"]:
                                self.state["notified_ids"].append(int(it["id"]))

            if self.state.get("min_vault_bridge_id") is None and any_mint_ok:
                self.state["min_vault_bridge_id"] = observed_max

            min_auto_id = self.state.get("min_auto_dispatch_id")
            min_vault_id = self.state.get("min_vault_bridge_id")
            notified = set(self.state.get("notified_ids") or [])
            dispatched = set(self.state.get("dispatched_ids") or [])
            bridged = set(self.state.get("vault_bridged_ids") or [])
            blocked = {str(k): v for k, v in (self.state.get("blocked_ids") or {}).items()}
            today = datetime.now().strftime("%Y-%m-%d")
            today_count = int((self.state.get("daily_dispatch_counts") or {}).get(today, 0))
            cap = int(self.config.get("daily_dispatch_cap", 20))
            grace_s = float(self.config.get("dispatch_grace_s", 15.0))

            dispatch_enabled = allow_dispatch and bool(self.config.get("auto_dispatch_enabled", False))
            vault_enabled = bool(self.config.get("vault_bridge_enabled", True))
            for a, c in caches.items():
                if not c.get("mint_ok"):
                    continue
                if vault_enabled and min_vault_id is not None:
                    for hid in c.get("recent_done_ids") or []:
                        if int(hid) > int(min_vault_id) and int(hid) not in bridged:
                            to_vault_bridge.append((a, int(hid)))
                            bridged.add(int(hid))
                for it in c.get("open_items") or []:
                    hid = int(it["id"])
                    if min_auto_id is not None and hid > int(min_auto_id) and hid not in notified:
                        to_notify.append((a, it))
                        self.state["notified_ids"].append(hid)
                        notified.add(hid)

                    if not dispatch_enabled or min_auto_id is None:
                        continue
                    if it.get("status") != "assigned":
                        continue
                    if hid <= int(min_auto_id) or hid in dispatched or str(hid) in blocked or hid in self._in_flight:
                        continue
                    created_ts = parse_created_ts(it.get("created_at") or "")
                    if created_ts > 0 and (ts - created_ts) < grace_s:
                        continue
                    if today_count >= cap:
                        continue
                    to_dispatch.append((a, it))
                    self._in_flight.add(hid)
                    today_count += 1

            self.state["notified_ids"] = self.state["notified_ids"][-500:]
            self.state["last_poll_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
            self.state["mint_ok"] = any_mint_ok
            self._save_state()

        if to_notify and self.config.get("notifications_enabled", True):
            first_a, first_it = to_notify[0]
            self.toast_fn(
                f"Handoff #{first_it['id']} -> {first_a}",
                f"From {first_it['sender']} [{first_it['status']}]: {first_it['preview']}",
            )

        for a, it in to_dispatch:
            self._executor.submit(self._run_dispatch_job, a, int(it["id"]))

        if to_vault_bridge:
            work_dir = Path(self.config.get("vault_work_dir") or (Path.home() / "Obsidian" / "notes" / "Work"))
            newly_bridged: list[int] = []
            for a, hid in to_vault_bridge:
                try:
                    res = self.ssh_fn(a, "handoff_read", handoff_id=hid)
                    item = dict(res.get("item") or res)
                    br = write_completed_handoff_note(item, a, work_dir)
                    self._log(f"Vault bridge #{hid} ({a}): {br.get('status')} {br.get('note_path', '')}")
                    newly_bridged.append(hid)
                except Exception as exc:
                    self._log(f"Vault bridge failed #{hid} ({a}): {exc}")
            if newly_bridged:
                with self._state_lock:
                    cur = list(self.state.get("vault_bridged_ids") or [])
                    for hid in newly_bridged:
                        if hid not in cur:
                            cur.append(hid)
                    self.state["vault_bridged_ids"] = cur[-500:]
                    self._save_state()

        return caches

    def _run_dispatch_job(self, agent: str, handoff_id: int) -> None:
        today = datetime.now().strftime("%Y-%m-%d")
        try:
            with self._agent_locks[agent]:
                res = self.dispatch_fn(
                    agent,
                    handoff_id,
                    self.ssh_fn,
                    self.config,
                    self._log,
                    lambda: touch_wake(self.wake_flag),
                    self.staging_dir,
                    self.logs_dir,
                )
        finally:
            with self._state_lock:
                self._in_flight.discard(handoff_id)

        status = res.get("status")
        with self._state_lock:
            if status == "completed":
                if handoff_id not in self.state["dispatched_ids"]:
                    self.state["dispatched_ids"].append(handoff_id)
                counts = self.state.setdefault("daily_dispatch_counts", {})
                counts[today] = int(counts.get(today, 0)) + 1
            elif status in ("blocked_p3", "blocked_secret", "blocked_hop"):
                self.state["blocked_ids"][str(handoff_id)] = status
            elif status == "already_claimed":
                if handoff_id not in self.state["dispatched_ids"]:
                    self.state["dispatched_ids"].append(handoff_id)
            elif status == "failed":
                if handoff_id not in self.state["dispatched_ids"]:
                    self.state["dispatched_ids"].append(handoff_id)
                errs = self.state.setdefault("recent_dispatch_errors", {}).setdefault(agent, [])
                errs.append({"id": handoff_id, "error": res.get("error", ""), "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
                self.state["recent_dispatch_errors"][agent] = errs[-5:]
            self.state["dispatched_ids"] = self.state["dispatched_ids"][-500:]
            self._save_state()

        if self.config.get("notifications_enabled", True):
            if status == "completed":
                self.toast_fn(f"Task #{handoff_id} completed ({agent})", "Auto-dispatched read+stage result delivered.")
            elif status in ("failed", "blocked_p3", "blocked_secret", "blocked_hop"):
                self.toast_fn(f"Task #{handoff_id} {status} ({agent})", str(res.get("error") or status))

    def run_daemon(self) -> int:
        if _pid_alive(_read_pid(self.pid_path)):
            print("Bus daemon already running.", file=sys.stderr)
            return 1
        self.stop_flag.unlink(missing_ok=True)
        atomic_write_text(self.pid_path, str(os.getpid()))
        self._log(f"Bus daemon started (pid={os.getpid()})")
        poll_s = max(1.0, float(self.config.get("poll_interval_s", 5.0)))
        try:
            while not self.stop_flag.exists():
                try:
                    self.poll_once(allow_dispatch=True)
                except Exception as exc:
                    self._log(f"Poll error: {exc}")
                deadline = time.monotonic() + poll_s
                while time.monotonic() < deadline:
                    if self.stop_flag.exists():
                        break
                    if self.wake_flag.exists():
                        self.wake_flag.unlink(missing_ok=True)
                        break
                    time.sleep(0.5)
        finally:
            self.stop_flag.unlink(missing_ok=True)
            self.pid_path.unlink(missing_ok=True)
            self._executor.shutdown(wait=False)
            self._log("Bus daemon stopped")
        return 0


def _read_pid(pid_path: Path) -> int | None:
    if not pid_path.is_file():
        return None
    try:
        return int(pid_path.read_text(encoding="utf-8").strip())
    except Exception:
        return None


def _pid_alive(pid: int | None) -> bool:
    if not pid or pid <= 0:
        return False
    if os.name == "nt":
        proc = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True,
            text=True,
            creationflags=CREATE_NO_WINDOW,
        )
        return str(pid) in (proc.stdout or "")
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def cmd_status(bus_dir: Path = BUS_DIR) -> dict:
    cfg = load_config(bus_dir / "config.json")
    pid = _read_pid(bus_dir / "bus.pid")
    running = _pid_alive(pid)
    state_path = bus_dir / "state.json"
    state = json.loads(state_path.read_text(encoding="utf-8")) if state_path.is_file() else {}
    agents_summary = {}
    for a in AGENTS:
        cp = bus_dir / "cache" / f"{a}.json"
        if cp.is_file():
            c = json.loads(cp.read_text(encoding="utf-8"))
            agents_summary[a] = {
                "mint_ok": c.get("mint_ok"),
                "updated_at": c.get("updated_at"),
                "open_count": len(c.get("open_items") or []),
                "open_ids": [i["id"] for i in (c.get("open_items") or [])],
                "error": c.get("error", ""),
            }
        else:
            agents_summary[a] = {"mint_ok": None, "open_count": 0, "open_ids": []}
    return {
        "running": running,
        "pid": pid if running else None,
        "auto_dispatch_enabled": bool(cfg.get("auto_dispatch_enabled", False)),
        "mint_ok": state.get("mint_ok"),
        "last_poll_at": state.get("last_poll_at"),
        "min_auto_dispatch_id": state.get("min_auto_dispatch_id"),
        "daily_dispatch_counts": state.get("daily_dispatch_counts", {}),
        "agents": agents_summary,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Banda OS Realtime Handoff Bus")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--once", action="store_true", help="Run one poll cycle and exit")
    group.add_argument("--daemon", action="store_true", help="Run background polling + dispatch loop")
    group.add_argument("--status", action="store_true", help="Print bus health and inbox counts")
    group.add_argument("--stop", action="store_true", help="Signal running bus daemon to stop")
    parser.add_argument("--allow-dispatch", action="store_true", help="Allow auto-dispatch during --once")
    args = parser.parse_args(argv)

    if args.status:
        print(json.dumps(cmd_status(), indent=2))
        return 0
    if args.stop:
        pid = _read_pid(PID_PATH)
        if not _pid_alive(pid):
            PID_PATH.unlink(missing_ok=True)
            print("Bus daemon not running.")
            return 0
        atomic_write_text(STOP_FLAG, str(time.time()))
        for _ in range(25):
            if not _pid_alive(pid):
                print("Bus daemon stopped.")
                return 0
            time.sleep(0.2)
        print("Timed out waiting for bus daemon to stop.", file=sys.stderr)
        return 1

    bus = HandoffBus()
    if args.once:
        bus.poll_once(allow_dispatch=args.allow_dispatch)
        print(json.dumps(cmd_status(), indent=2))
        return 0
    return bus.run_daemon()


if __name__ == "__main__":
    sys.exit(main())
