"""Comprehensive Windows unit & integration tests for Unified Banda OS Memory."""
from __future__ import annotations

from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

import banda_memory as bm
import memory_governance_audit as mga
import memory_ingest as mi


class UnifiedMemoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="unified_mem_test_"))
        self.hermes = self.tmp / "hermes"
        self.callosum = self.tmp / "callosum"
        self.obs = self.tmp / "Obsidian" / "notes"
        self.brain = self.tmp / "brain"

        (self.callosum / "Agent_Briefs").mkdir(parents=True)
        (self.callosum / "Decisions").mkdir(parents=True)
        (self.callosum / "Reading List").mkdir(parents=True)
        (self.callosum / "Evernote").mkdir(parents=True)
        (self.obs / "Work" / "proj-x").mkdir(parents=True)
        (self.obs / "Hermes" / "Ops").mkdir(parents=True)
        (self.obs / "Thinking").mkdir(parents=True)
        (self.hermes / "integrations" / "context" / "proj-x").mkdir(parents=True)
        self.brain.mkdir(parents=True)

        (self.callosum / "Agent_Briefs" / "_template.md").write_text("# template", encoding="utf-8")
        (self.callosum / "Agent_Briefs" / "index.md").write_text(
            "<!-- BRIEFS_INDEX_START -->\n_empty_\n<!-- BRIEFS_INDEX_END -->\n",
            encoding="utf-8",
        )
        (self.callosum / "Decisions" / "_template.md").write_text("# template", encoding="utf-8")
        (self.callosum / "Decisions" / "index.md").write_text(
            "<!-- DECISIONS_INDEX_START -->\n_empty_\n<!-- DECISIONS_INDEX_END -->\n",
            encoding="utf-8",
        )
        (self.callosum / "Agent_Briefs" / "JOB-2026-114.md").write_text(
            "---\njob_id: JOB-2026-114\nproject: proj-x\nowner_agent: codex\n"
            "platform_lock: windows\nstatus: open\ngate_level: L1\n"
            "updated: 2026-11-26 19:00\n---\n\n# Cohort Validation\nCheck dengue cohort schema.\n",
            encoding="utf-8",
        )
        (self.callosum / "Decisions" / "DEC-20261126-001.md").write_text(
            "---\ndecision_id: DEC-20261126-001\ntitle: Zero-Lock FTS5\n"
            "status: proposed\ngate_level: L2\nupdated: 2026-11-26 19:05\n---\n\n# Decision\nUse FTS5.\n",
            encoding="utf-8",
        )
        (self.callosum / "Reading List" / "sepsis-note.md").write_text("# Sepsis\nLactate clearance.", encoding="utf-8")
        (self.callosum / "Evernote" / "old.md").write_text("Evernote legacy ignored", encoding="utf-8")
        (self.obs / "Work" / "proj-x" / "2026-11-26 1900 codex.md").write_text("# Session\nHandoff done.", encoding="utf-8")
        (self.obs / "Hermes" / "Ops" / "map.md").write_text("# Ops\nMint is primary.", encoding="utf-8")
        (self.obs / "Thinking" / "Journal.md").write_text("Thinking area must never be indexed.", encoding="utf-8")
        (self.callosum / "Reading List" / "leak-p3.md").write_text("Patient BHT 123456 NIC 901234567V", encoding="utf-8")
        (self.callosum / "Reading List" / "api-leak.md").write_text("token sk-1234567890abcdef", encoding="utf-8")
        (self.callosum / "Reading List" / "my-secret.md").write_text("harmless filename should be excluded", encoding="utf-8")
        (self.hermes / "integrations" / "context" / "proj-x" / "BRIEF.md").write_text("# proj-x\nContext pack.", encoding="utf-8")

        # Create synthetic memory_store.db
        facts_db = self.hermes / "memory_store.db"
        con = sqlite3.connect(str(facts_db))
        con.execute(
            "CREATE TABLE facts (fact_id INTEGER PRIMARY KEY, content TEXT, category TEXT, tags TEXT, updated_at TEXT)"
        )
        con.execute("INSERT INTO facts VALUES (1, 'Mint runs Celeron N4500 with no AVX', 'infra', 'mint', '2026-11-26')")
        con.execute("INSERT INTO facts VALUES (2, 'BHT 554433 should be blocked', 'p3', '', '2026-11-26')")
        con.commit()
        con.close()

        self.index_db = self.tmp / "memory_index.sqlite3"
        self.paths = {
            "home": self.tmp,
            "hermes_home": self.hermes,
            "callosum_root": self.callosum,
            "obsidian_notes": self.obs,
            "brain_dir": self.brain,
            "gbrain_home": self.tmp / "gbrain",
            "gbrain_exe": self.tmp / "missing_gbrain",
            "facts_db": facts_db,
            "index_db": self.index_db,
            "context_dir": self.hermes / "integrations" / "context",
        }

    def test_01_ingest_excludes_thinking_evernote_p3_secret_and_indexes_facts(self) -> None:
        rep = mi.run_ingest(paths=self.paths, mirror_brain=True, sync_gbrain=False, index_db=self.index_db)
        self.assertEqual(rep["blocked_p3"], 2)  # 1 md + 1 fact
        self.assertEqual(rep["blocked_secret"], 1)
        self.assertEqual(rep["blocked_excluded"], 1)
        self.assertEqual(rep["facts_indexed"], 1)
        self.assertIn("JOB-2026-114", (self.callosum / "Agent_Briefs" / "index.md").read_text(encoding="utf-8"))
        self.assertIn("DEC-20261126-001", (self.callosum / "Decisions" / "index.md").read_text(encoding="utf-8"))

        # Confirm Thinking & Evernote are absent from both brain/ and index_db
        s_think = bm.search_memory("Thinking area", index_db=self.index_db)
        self.assertEqual(s_think["count"], 0)
        s_ever = bm.search_memory("Evernote legacy", index_db=self.index_db)
        self.assertEqual(s_ever["count"], 0)

        # Confirm valid records + holographic facts are searchable
        s_fact = bm.search_memory("Celeron N4500", index_db=self.index_db)
        self.assertEqual(s_fact["count"], 1)
        self.assertEqual(s_fact["results"][0]["gbrain_uri"], "fact://1")

    def test_02_mirror_idempotency_and_prune(self) -> None:
        mi.run_ingest(paths=self.paths, mirror_brain=True, sync_gbrain=False, index_db=self.index_db)
        rep2 = mi.run_ingest(paths=self.paths, mirror_brain=True, sync_gbrain=False, index_db=self.index_db)
        self.assertEqual(rep2["mirrored_written"], 0)
        self.assertGreater(rep2["mirrored_unchanged"], 0)

        # Delete a source file and verify mirror prune removes it
        (self.callosum / "Reading List" / "sepsis-note.md").unlink()
        rep3 = mi.run_ingest(paths=self.paths, mirror_brain=True, sync_gbrain=False, index_db=self.index_db)
        self.assertEqual(rep3["mirrored_pruned"], 1)

    def test_03_governance_audit_clean(self) -> None:
        mi.run_ingest(paths=self.paths, mirror_brain=True, sync_gbrain=False, index_db=self.index_db)
        audit_paths = {
            "index_db": self.index_db,
            "brain": self.brain,
            "callosum": self.callosum,
        }
        aud = mga.audit_memory(paths=audit_paths, check_mint=False)
        self.assertTrue(aud["ok"], f"Unexpected violations: {aud['violations']}")
        self.assertEqual(aud["violation_count"], 0)

    def test_04_mcp_server_memory_tools_smoke(self) -> None:
        orig_argv = sys.argv[:]
        try:
            sys.argv = ["server.py", "antigravity"]
            import server
            res = server.memory_search("sepsis", limit=2)
            self.assertTrue(res["ok"])
            self.assertGreaterEqual(res["count"], 1)
            decs = server.memory_decisions()
            self.assertTrue(any(d["decision_id"] == "DEC-20261126-001" for d in decs))
            ptr = server.format_pointer_handoff(
                "JOB-2026-114", "codex", "callosum/Agent_Briefs/JOB-2026-114.md",
                gbrain_refs=["gbrain://page/decisions/dec-20261126-001-unified-memory-architecture"],
                codegraph_entry="banda_memory.py::search_memory",
            )
            self.assertEqual(ptr["from_agent"], "antigravity")
            self.assertEqual(ptr["to_agent"], "codex")
        finally:
            sys.argv = orig_argv


if __name__ == "__main__":
    unittest.main()
