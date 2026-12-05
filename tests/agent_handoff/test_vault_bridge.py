"""Unit tests for Obsidian Work vault indexer, handoff bridge, and bus integration."""
from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import handoff_bus
import handoff_vault_bridge
import rebuild_work_index
from test_handoff_bus import FakeMailbox


class TestVaultBridge(unittest.TestCase):
    def test_01_extract_project_slug(self):
        with tempfile.TemporaryDirectory() as td:
            pj = Path(td) / "projects.json"
            pj.write_text(
                json.dumps({"projects": [{"slug": "project-alpha"}, {"slug": "clinical-study-a"}]}),
                encoding="utf-8",
            )
            self.assertEqual(
                handoff_vault_bridge.extract_project_slug("project: custom-pilot\nCheck files", pj),
                "custom-pilot",
            )
            self.assertEqual(
                handoff_vault_bridge.extract_project_slug("Update for prj_agent-os-core", pj),
                "agent-os-core",
            )
            self.assertEqual(
                handoff_vault_bridge.extract_project_slug("Draft section for clinical-study-a", pj),
                "clinical-study-a",
            )
            self.assertEqual(
                handoff_vault_bridge.extract_project_slug("Quick unrelated check", pj),
                "general",
            )

    def test_02_write_note_guards_collision_and_word_cap(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td) / "Work"
            dt = datetime(2026, 11, 25, 21, 5)

            # P3 & secret blocked fail-closed
            b_p3 = handoff_vault_bridge.write_completed_handoff_note(
                {"id": 101, "sender": "codex", "message": "Check BHT 445566", "output": "ok"},
                "claude",
                work,
                now_dt=dt,
            )
            self.assertEqual(b_p3["status"], "blocked_p3")
            b_sec = handoff_vault_bridge.write_completed_handoff_note(
                {"id": 102, "sender": "codex", "message": "ok", "output": "token sk-live-1234567890abcdef"},
                "claude",
                work,
                now_dt=dt,
            )
            self.assertEqual(b_sec["status"], "blocked_secret")
            self.assertFalse((work / "general").exists())

            # Long message/output trimmed < 150 words + collision avoids overwrite + links artifact
            long_msg = "project: project-alpha " + ("word " * 120)
            long_out = "result " * 140 + "\n[auto-dispatched claude | artifact: C:\\staging\\res.md]"
            r1 = handoff_vault_bridge.write_completed_handoff_note(
                {"id": 103, "sender": "hermes", "message": long_msg, "output": long_out},
                "claude",
                work,
                now_dt=dt,
            )
            self.assertEqual(r1["status"], "written")
            p1 = Path(r1["note_path"])
            self.assertEqual(p1.name, "2026-11-25 2105 claude.md")
            meta1, body1 = rebuild_work_index.parse_frontmatter(p1.read_text(encoding="utf-8"))
            self.assertEqual(meta1["project"], "project-alpha")
            self.assertEqual(meta1["status"], "done")
            self.assertIn("C:\\staging\\res.md", meta1["files"])
            self.assertLess(len(body1.split()), 150)

            r2 = handoff_vault_bridge.write_completed_handoff_note(
                {"id": 104, "sender": "codex", "message": "project: project-alpha", "output": "Second output"},
                "claude",
                work,
                now_dt=dt,
            )
            p2 = Path(r2["note_path"])
            self.assertEqual(p2.name, "2026-11-25 2105 claude-104.md")
            self.assertTrue(p1.is_file() and p2.is_file())

    def test_03_rebuild_work_index_and_48h_stale_flag(self):
        with tempfile.TemporaryDirectory() as td:
            work = Path(td) / "Work"
            now = time.time()

            # Stale open project (> 50h old)
            stale_dir = work / "alpha-proj"
            stale_dir.mkdir(parents=True)
            (stale_dir / "2026-11-20 0900 claude.md").write_text(
                "---\nproject: alpha-proj\nagent: claude\nstatus: in_progress\nnext_action: \"Finish step 2\"\nfiles: []\nupdated: 2026-11-20 09:00\n---\n\nOpen.\n",
                encoding="utf-8",
            )

            # Done project (> 72h old, NOT stale because status == done)
            done_dir = work / "beta-proj"
            done_dir.mkdir(parents=True)
            (done_dir / "2026-11-20 0900 codex.md").write_text(
                "---\nproject: beta-proj\nagent: codex\nstatus: done\nnext_action: \"none\"\nfiles: []\nupdated: 2026-11-20 09:00\n---\n\nDone.\n",
                encoding="utf-8",
            )

            # Project with work files and zero handoff notes (>48h old)
            unnoted = work / "gamma-proj"
            unnoted.mkdir(parents=True)
            art = unnoted / "raw_notes.txt"
            art.write_text("work", encoding="utf-8")
            old_t = now - 60 * 3600
            os.utime(art, (old_t, old_t))

            res = rebuild_work_index.rebuild_index(work, now=now, stale_hours=48.0)
            self.assertEqual(res["project_count"], 3)
            self.assertEqual(res["stale_count"], 2)
            idx_text = (work / "index.md").read_text(encoding="utf-8")
            self.assertIn("alpha-proj", idx_text)
            self.assertIn("beta-proj", idx_text)
            self.assertIn("gamma-proj", idx_text)
            self.assertIn("status `in_progress` older than 48h", idx_text)
            self.assertIn("work files present with no handoff note", idx_text)
            self.assertNotIn("beta-proj`: status", idx_text)

    def test_04_bus_bridges_newly_done_handoff_once(self):
        mb = FakeMailbox(
            [{"id": 77, "sender": "codex", "recipient": "claude", "message": "old", "status": "done"}]
        )
        with tempfile.TemporaryDirectory() as td:
            work = Path(td) / "Work"
            bus = handoff_bus.HandoffBus(
                bus_dir=Path(td) / "bus",
                ssh_fn=mb.ssh,
                config={
                    **handoff_bus.DEFAULT_CONFIG,
                    "poll_stagger_s": 0.0,
                    "auto_dispatch_enabled": False,
                    "vault_bridge_enabled": True,
                    "vault_work_dir": str(work),
                },
                toast_fn=lambda *_: None,
            )
            # First poll sets baseline min_vault_bridge_id = 77 -> does NOT retroactively bridge #77
            bus.poll_once(allow_dispatch=False)
            self.assertEqual(bus.state["min_vault_bridge_id"], 77)
            self.assertFalse((work / "general").exists())

            # New handoff #78 completed -> bridged once to Work/project-alpha/
            mb.rows[78] = {
                "id": 78,
                "sender": "codex",
                "recipient": "claude",
                "message": "project: project-alpha\nCheck table",
                "output": "Checked and clean.",
                "status": "done",
            }
            bus.poll_once(allow_dispatch=False)
            alpha_notes = list((work / "project-alpha").glob("*.md"))
            self.assertEqual(len(alpha_notes), 1)
            self.assertIn(78, bus.state["vault_bridged_ids"])

            # Subsequent poll does NOT create duplicate note
            bus.poll_once(allow_dispatch=False)
            self.assertEqual(len(list((work / "project-alpha").glob("*.md"))), 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
