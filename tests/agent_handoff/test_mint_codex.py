import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import mint_codex


class MintCodexTests(unittest.TestCase):
    def test_prompt_hash_is_deterministic_12_hex(self):
        h1 = mint_codex.prompt_hash("fixed prompt")
        h2 = mint_codex.prompt_hash("fixed prompt")
        self.assertEqual(h1, h2)
        self.assertEqual(len(h1), 12)
        self.assertNotEqual(h1, mint_codex.prompt_hash("other prompt"))

    def test_clean_worker_env_strips_api_keys(self):
        with mock.patch.dict(
            "os.environ",
            {
                "GEMINI_API_KEY": "secret-g",
                "OPENAI_API_KEY": "secret-o",
                "ANTHROPIC_API_KEY": "secret-a",
                "KEEP_ME": "ok",
            },
            clear=False,
        ):
            env = mint_codex.clean_worker_env(None)
        self.assertNotIn("GEMINI_API_KEY", env)
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertEqual(env["KEEP_ME"], "ok")

    def test_parse_claude_json_normalizes_usage_and_cache(self):
        sample = json.dumps({
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "result": "READY",
            "duration_ms": 1068,
            "total_cost_usd": 0.0003888,
            "usage": {
                "input_tokens": 2,
                "cache_creation_input_tokens": 1933,
                "cache_read_input_tokens": 649,
                "output_tokens": 4,
                "output_tokens_details": {"thinking_tokens": 0},
            },
            "modelUsage": {"claude-haiku-5-5": {"inputTokens": 2}},
        })
        out = mint_codex.parse_claude_json(sample, "haiku", "abc123def456", 1100)
        self.assertTrue(out["ok"])
        self.assertEqual(out["text"], "READY")
        self.assertEqual(out["model"], "claude-haiku-5-5")
        self.assertEqual(out["billing_lane"], "subscription:claude-team-org")
        self.assertTrue(out["usage_known"])
        self.assertEqual(out["usage"]["input_tokens"], 2584)
        self.assertEqual(out["usage"]["uncached_input_tokens"], 2)
        self.assertEqual(out["usage"]["cached_tokens"], 649)
        self.assertEqual(out["usage"]["cache_creation_tokens"], 1933)
        self.assertEqual(out["usage"]["output_tokens"], 4)
        self.assertAlmostEqual(out["usage"]["list_cost_usd"], 0.0003888)

    def test_parse_codex_jsonl_success_and_error(self):
        sample = "\n".join([
            json.dumps({"type": "thread.started", "thread_id": "t1"}),
            json.dumps({"type": "item.completed", "item": {"id": "item_0", "type": "agent_message", "text": "READY"}}),
            json.dumps({"type": "turn.completed", "usage": {"input_tokens": 26940, "cached_input_tokens": 13952, "cache_write_input_tokens": 0, "output_tokens": 5, "reasoning_output_tokens": 0}}),
        ])
        out = mint_codex.parse_codex_jsonl(sample, "gpt-6.2-sol", "abc123def456", 900)
        self.assertTrue(out["ok"])
        self.assertEqual(out["text"], "READY")
        self.assertEqual(out["billing_lane"], "subscription:chatgpt-oauth")
        self.assertEqual(out["usage"]["input_tokens"], 26940)
        self.assertEqual(out["usage"]["cached_tokens"], 13952)
        self.assertEqual(out["usage"]["uncached_input_tokens"], 12988)

        err_sample = json.dumps({"type": "error", "message": "quota exceeded"})
        err_out = mint_codex.parse_codex_jsonl(err_sample, "gpt-6.2-sol", "abc123def456", 500)
        self.assertFalse(err_out["ok"])
        self.assertIn("quota exceeded", err_out["error"])

    def test_gemini_worker_returns_honest_unavailable_error(self):
        out = mint_codex.run_worker({"worker": "gemini", "prompt": "hi"})
        self.assertFalse(out["ok"])
        self.assertFalse(out["usage_known"])
        self.assertEqual(out["billing_lane"], "unavailable:gemini-cli")
        self.assertIn("IneligibleTierError", out["error"])

    def test_sandbox_rejects_nonempty_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            non_empty = base / "claude_ro"
            non_empty.mkdir()
            (non_empty / "stray.txt").write_text("x", encoding="utf-8")
            with mock.patch.object(mint_codex, "SANDBOX_BASE", base):
                with self.assertRaises(RuntimeError):
                    mint_codex.ensure_empty_sandbox("claude_ro")


if __name__ == "__main__":
    unittest.main(verbosity=2)
