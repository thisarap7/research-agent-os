"""Isolated unit tests for the Realtime Cross-Platform Handoff Bus."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import handoff_bus
import handoff_dispatch
import handoff_hook


class FakeMailbox:
    """In-memory mock of Mint mcp_intake for isolated testing."""

    def __init__(self, rows: list[dict] | None = None):
        self.rows: dict[int, dict] = {int(r["id"]): dict(r) for r in (rows or [])}
        self.calls: list[tuple[str, str, dict]] = []
        self.fail_agents: set[str] = set()

    def ssh(self, agent: str, action: str, **fields) -> dict:
        self.calls.append((agent, action, fields))
        if agent in self.fail_agents:
            raise RuntimeError(f"Mint unreachable for {agent}")
        if action == "handoff_list":
            after_id = int(fields.get("after_id", 0))
            limit = int(fields.get("limit", 50))
            matched = [
                {
                    "id": r["id"],
                    "sender": r["sender"],
                    "preview": r["message"][:160],
                    "reply_to": r.get("reply_to"),
                    "created_at": r.get("created_at", "2026-11-25 10:00:00"),
                    "status": r.get("status", "new"),
                    "fallback": r.get("fallback", "prep"),
                    "prep_artifact": r.get("prep_artifact", ""),
                    "remaining": r.get("remaining", ""),
                }
                for r in sorted(self.rows.values(), key=lambda x: x["id"])
                if r.get("recipient") == agent and int(r["id"]) > after_id
            ][:limit]
            return {"items": matched}
        if action == "handoff_read":
            hid = int(fields["handoff_id"])
            row = self.rows.get(hid)
            if not row or (row.get("recipient") != agent and row.get("sender") != agent):
                raise RuntimeError("Handoff unavailable")
            return {"item": dict(row)}
        if action == "handoff_claim":
            hid = int(fields["handoff_id"])
            row = self.rows.get(hid)
            if not row or row.get("recipient") != agent:
                raise RuntimeError("Handoff unavailable")
            if row.get("status") not in ("new", "assigned", "prepared:mint"):
                raise RuntimeError(f"Handoff {hid} is in status '{row.get('status')}', cannot claim.")
            row["status"] = f"claimed:{agent}"
            return {"item": dict(row)}
        if action == "handoff_complete":
            hid = int(fields["task_id"])
            row = self.rows.get(hid)
            if not row or row.get("recipient") != agent:
                raise RuntimeError("Task unavailable")
            row["status"] = "done"
            row["output"] = fields["output"]
            return {"task_id": hid, "status": "done"}
        raise ValueError(f"Unknown action: {action}")


class TestRealtimeHandoffBus(unittest.TestCase):
    def test_01_pagination_over_50_items_and_atomic_cache(self):
        rows = []
        # 65 items addressed to codex: #1..#44 passive baseline, #45..#64 new/done, #65 assigned
        for i in range(1, 66):
            status = "new"
            if i == 50:
                status = "done"
            elif i == 65:
                status = "assigned"
            rows.append(
                {
                    "id": i,
                    "sender": "claude",
                    "recipient": "codex",
                    "message": f"Message {i}",
                    "created_at": "2026-11-25 09:00:00",
                    "status": status,
                }
            )
        mb = FakeMailbox(rows)
        with tempfile.TemporaryDirectory() as td:
            bus = handoff_bus.HandoffBus(bus_dir=Path(td), ssh_fn=mb.ssh, config={**handoff_bus.DEFAULT_CONFIG, "poll_stagger_s": 0.0}, toast_fn=lambda *_: None)
            caches = bus.poll_once(allow_dispatch=False)
            codex_cache = caches["codex"]
            self.assertTrue(codex_cache["mint_ok"])
            self.assertEqual(codex_cache["max_id"], 65)
            open_ids = [i["id"] for i in codex_cache["open_items"]]
            self.assertIn(65, open_ids)
            self.assertNotIn(44, open_ids)  # baseline <= 44 filtered from active items
            self.assertNotIn(50, open_ids)  # done excluded
            self.assertEqual(codex_cache["baseline_new_count"], 44)
            self.assertTrue((Path(td) / "cache" / "codex.json").is_file())
            self.assertTrue((Path(td) / "cache" / "INBOX_SUMMARY.md").is_file())

    def test_02_hooks_contract_and_dedupe_all_platforms(self):
        with tempfile.TemporaryDirectory() as td:
            cache_dir = Path(td) / "cache"
            cache_dir.mkdir()
            seen_path = Path(td) / "hook_seen.json"
            for agent in ("antigravity", "claude", "codex"):
                (cache_dir / f"{agent}.json").write_text(
                    json.dumps(
                        {
                            "agent": agent,
                            "fingerprint": "fp-1",
                            "open_items": [
                                {
                                    "id": 78,
                                    "sender": "hermes",
                                    "status": "assigned",
                                    "preview": "Check staged patch",
                                }
                            ],
                        }
                    ),
                    encoding="utf-8",
                )

            # Antigravity SessionStart -> JSON injectSteps
            out_agy = handoff_hook.run_hook(
                "antigravity",
                "SessionStart",
                {"conversationId": "conv-1", "hookEventName": "SessionStart"},
                cache_dir=cache_dir,
                seen_path=seen_path,
                now=1000.0,
            )
            self.assertIsNotNone(out_agy)
            payload = {"injectSteps": [{"systemMessage": {"systemMessage": out_agy}}]}
            self.assertIn("#78", payload["injectSteps"][0]["systemMessage"]["systemMessage"])

            # Repeated PreInvocation with unchanged fingerprint -> deduped (None -> "{}")
            out_agy_2 = handoff_hook.run_hook(
                "antigravity",
                "PreInvocation",
                {"conversationId": "conv-1", "hookEventName": "PreInvocation"},
                cache_dir=cache_dir,
                seen_path=seen_path,
                now=1005.0,
            )
            self.assertIsNone(out_agy_2)

            # New item updates fingerprint -> re-emits
            (cache_dir / "antigravity.json").write_text(
                json.dumps(
                    {
                        "agent": "antigravity",
                        "fingerprint": "fp-2",
                        "open_items": [
                            {"id": 78, "sender": "hermes", "status": "assigned", "preview": "Check staged patch"},
                            {"id": 79, "sender": "codex", "status": "new", "preview": "FYI update"},
                        ],
                    }
                ),
                encoding="utf-8",
            )
            out_agy_3 = handoff_hook.run_hook(
                "antigravity",
                "PreInvocation",
                {"conversationId": "conv-1", "hookEventName": "PreInvocation"},
                cache_dir=cache_dir,
                seen_path=seen_path,
                now=1010.0,
            )
            self.assertIsNotNone(out_agy_3)
            self.assertIn("#79", out_agy_3)

            # Claude & Codex plain text + dedupe + timing
            t0 = time.monotonic()
            c1 = handoff_hook.run_hook("claude", "SessionStart", {"session_id": "c1"}, cache_dir=cache_dir, seen_path=seen_path, now=1015.0)
            c2 = handoff_hook.run_hook("claude", "UserPromptSubmit", {"session_id": "c1"}, cache_dir=cache_dir, seen_path=seen_path, now=1016.0)
            x1 = handoff_hook.run_hook("codex", "SessionStart", {"thread_id": "x1"}, cache_dir=cache_dir, seen_path=seen_path, now=1017.0)
            elapsed_ms = (time.monotonic() - t0) * 1000
            self.assertIn("#78", c1)
            self.assertIsNone(c2)
            self.assertIn("#78", x1)
            self.assertLess(elapsed_ms, 100.0)

            # Worker recursion guard
            with mock.patch.dict(os.environ, {"HANDOFF_BUS_WORKER": "1"}):
                self.assertIsNone(
                    handoff_hook.run_hook("antigravity", "SessionStart", {"conversationId": "conv-2"}, cache_dir=cache_dir, seen_path=seen_path)
                )

    def test_03_auto_dispatch_eligibility_and_baseline(self):
        # Initial backlog #74 (assigned) must NOT auto-dispatch on startup
        rows = [
            {
                "id": 74,
                "sender": "codex",
                "recipient": "antigravity",
                "message": "Old backlog",
                "created_at": "2026-11-23 14:17:54",
                "status": "assigned",
            }
        ]
        mb = FakeMailbox(rows)
        dispatched = []

        def fake_dispatch(agent, hid, *args, **kwargs):
            dispatched.append((agent, hid))
            return {"status": "completed", "handoff_id": hid, "agent": agent}

        with tempfile.TemporaryDirectory() as td:
            # Default auto_dispatch_enabled=False -> notifies only, never auto-dispatches
            bus_off = handoff_bus.HandoffBus(bus_dir=Path(td) / "off", ssh_fn=mb.ssh, config={**handoff_bus.DEFAULT_CONFIG, "poll_stagger_s": 0.0}, dispatch_fn=fake_dispatch, toast_fn=lambda *_: None)
            bus_off.poll_once(allow_dispatch=True, now=1_795_600_000.0)
            mb.rows[740] = {"id": 740, "sender": "hermes", "recipient": "claude", "message": "Should stay parked", "created_at": "2026-11-25 10:00:00", "status": "assigned"}
            bus_off.poll_once(allow_dispatch=True, now=handoff_bus.parse_created_ts("2026-11-25 10:10:00"))
            bus_off._executor.shutdown(wait=True)
            self.assertEqual(dispatched, [])
            mb.rows.pop(740, None)

            bus = handoff_bus.HandoffBus(bus_dir=Path(td), ssh_fn=mb.ssh, config={**handoff_bus.DEFAULT_CONFIG, "poll_stagger_s": 0.0, "auto_dispatch_enabled": True}, dispatch_fn=fake_dispatch, toast_fn=lambda *_: None)
            bus.poll_once(allow_dispatch=True, now=1_795_600_000.0)
            bus._executor.shutdown(wait=True)
            self.assertEqual(dispatched, [])
            self.assertEqual(bus.state["min_auto_dispatch_id"], 74)

            # Add #75 passive new (should notify only, NOT dispatch) and #76 assigned too young (grace_s) and #77 assigned ready
            mb.rows[75] = {"id": 75, "sender": "claude", "recipient": "codex", "message": "Passive note", "created_at": "2026-11-25 10:00:00", "status": "new"}
            mb.rows[76] = {"id": 76, "sender": "claude", "recipient": "codex", "message": "Young task", "created_at": "2026-11-25 10:09:55", "status": "assigned"}
            mb.rows[77] = {"id": 77, "sender": "hermes", "recipient": "claude", "message": "Ready task", "created_at": "2026-11-25 10:00:00", "status": "assigned"}

            # 2026-11-25 10:10:00 UTC = 1795601400? Let's compute exact timestamp via parse_created_ts
            now_ts = handoff_bus.parse_created_ts("2026-11-25 10:10:00")
            bus._executor = handoff_bus.ThreadPoolExecutor(max_workers=2)
            bus.poll_once(allow_dispatch=True, now=now_ts)
            bus._executor.shutdown(wait=True)
            self.assertEqual(dispatched, [("claude", 77)])

            # Poll again at +30s -> #76 passes 15s grace and dispatches once, #77 does NOT re-dispatch
            bus._executor = handoff_bus.ThreadPoolExecutor(max_workers=2)
            bus.poll_once(allow_dispatch=True, now=now_ts + 30)
            bus._executor.shutdown(wait=True)
            self.assertEqual(dispatched, [("claude", 77), ("codex", 76)])

            # Poll again at +60s -> neither #76 nor #77 re-dispatches
            bus._executor = handoff_bus.ThreadPoolExecutor(max_workers=2)
            bus.poll_once(allow_dispatch=True, now=now_ts + 60)
            bus._executor.shutdown(wait=True)
            self.assertEqual(dispatched, [("claude", 77), ("codex", 76)])

    def test_04_safety_guards_p3_secret_hop_cap(self):
        rows = [
            {"id": 80, "sender": "codex", "recipient": "claude", "message": "Patient BHT 123456 ward 4", "status": "assigned"},
            {"id": 81, "sender": "codex", "recipient": "claude", "message": "Use token sk-proj-1234567890abcdef", "status": "assigned"},
            {"id": 82, "sender": "codex", "recipient": "claude", "message": "[HOP:3] Bounce again", "status": "assigned"},
        ]
        mb = FakeMailbox(rows)
        with tempfile.TemporaryDirectory() as td:
            for hid, expected in ((80, "blocked_p3"), (81, "blocked_secret"), (82, "blocked_hop")):
                res = handoff_dispatch.dispatch_task(
                    "claude",
                    hid,
                    mb.ssh,
                    config={"max_hops": 3},
                    staging_base=Path(td) / "staging",
                    logs_dir=Path(td) / "logs",
                )
                self.assertEqual(res["status"], expected)
            # Confirm handoff_claim was never called for any blocked item
            claim_calls = [c for c in mb.calls if c[1] == "handoff_claim"]
            self.assertEqual(claim_calls, [])

            # Daily cap enforcement in bus
            mb2 = FakeMailbox(
                [
                    {"id": 10, "sender": "codex", "recipient": "claude", "message": "base", "created_at": "2026-11-25 09:00:00", "status": "done"},
                ]
            )
            dispatched = []
            bus = handoff_bus.HandoffBus(
                bus_dir=Path(td) / "bus_cap",
                ssh_fn=mb2.ssh,
                config={**handoff_bus.DEFAULT_CONFIG, "daily_dispatch_cap": 1, "poll_stagger_s": 0.0, "auto_dispatch_enabled": True},
                dispatch_fn=lambda a, h, *_: dispatched.append(h) or {"status": "completed"},
                toast_fn=lambda *_: None,
            )
            bus.poll_once(allow_dispatch=True, now=handoff_bus.parse_created_ts("2026-11-25 10:00:00"))
            bus._executor.shutdown(wait=True)
            mb2.rows[11] = {"id": 11, "sender": "codex", "recipient": "claude", "message": "t1", "created_at": "2026-11-25 10:00:00", "status": "assigned"}
            mb2.rows[12] = {"id": 12, "sender": "codex", "recipient": "hermes", "message": "t2", "created_at": "2026-11-25 10:00:00", "status": "assigned"}
            bus._executor = handoff_bus.ThreadPoolExecutor(max_workers=2)
            bus.poll_once(allow_dispatch=True, now=handoff_bus.parse_created_ts("2026-11-25 10:05:00"))
            bus._executor.shutdown(wait=True)
            self.assertEqual(len(dispatched), 1)

    def test_05_atomic_claim_race_and_worker_parsers(self):
        # Parser checks
        self.assertEqual(handoff_dispatch.parse_claude_json('{"subtype":"success","is_error":false,"result":"done-c"}'), (True, "done-c", ""))
        self.assertEqual(
            handoff_dispatch.parse_codex_jsonl('{"type":"item.completed","item":{"type":"agent_message","text":"done-x"}}\n'),
            (True, "done-x", ""),
        )
        self.assertEqual(handoff_dispatch.parse_agy_json('{"status":"SUCCESS","response":"done-a"}'), (True, "done-a", ""))

        rows = [
            {"id": 90, "sender": "hermes", "recipient": "codex", "message": "Run read-only audit", "status": "claimed:codex"},
            {"id": 91, "sender": "hermes", "recipient": "claude", "message": "Draft plan", "status": "assigned"},
        ]
        mb = FakeMailbox(rows)
        with tempfile.TemporaryDirectory() as td:
            # Already claimed -> aborts without spawning worker
            with mock.patch.dict(handoff_dispatch.RUNNERS, {"codex": mock.MagicMock()}):
                res90 = handoff_dispatch.dispatch_task("codex", 90, mb.ssh, staging_base=Path(td) / "s", logs_dir=Path(td) / "l")
                self.assertEqual(res90["status"], "already_claimed")
                handoff_dispatch.RUNNERS["codex"].assert_not_called()

            # Valid task -> runs mocked runner, writes result.md, calls handoff_complete & wake_fn
            woke = []
            fake_runner = mock.MagicMock(return_value=(True, "Audit complete.", "", "LOG"))
            with mock.patch.dict(handoff_dispatch.RUNNERS, {"claude": fake_runner}):
                res91 = handoff_dispatch.dispatch_task(
                    "claude",
                    91,
                    mb.ssh,
                    wake_fn=lambda: woke.append(True),
                    staging_base=Path(td) / "s",
                    logs_dir=Path(td) / "l",
                )
            self.assertEqual(res91["status"], "completed")
            self.assertTrue(Path(res91["result_path"]).is_file())
            self.assertEqual(mb.rows[91]["status"], "done")
            self.assertIn("[auto-dispatched claude | read+stage", mb.rows[91]["output"])
            self.assertEqual(woke, [True])

    def test_06_mint_offline_graceful_degradation(self):
        mb = FakeMailbox([{"id": 45, "sender": "codex", "recipient": "hermes", "message": "Hi", "status": "new"}])
        with tempfile.TemporaryDirectory() as td:
            bus = handoff_bus.HandoffBus(bus_dir=Path(td), ssh_fn=mb.ssh, config={**handoff_bus.DEFAULT_CONFIG, "poll_stagger_s": 0.0}, toast_fn=lambda *_: None)
            bus.poll_once(allow_dispatch=False)
            mb.fail_agents.update(("antigravity", "claude", "codex", "hermes"))
            caches = bus.poll_once(allow_dispatch=False)
            self.assertFalse(caches["hermes"]["mint_ok"])
            self.assertFalse(bus.state["mint_ok"])
            # Cached item preserved during outage
            self.assertEqual([i["id"] for i in caches["hermes"]["open_items"]], [45])


if __name__ == "__main__":
    unittest.main(verbosity=2)
