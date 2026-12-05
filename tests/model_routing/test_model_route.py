"""Unit tests for policy-driven model routing and P3 fail-closed guarantees."""
from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest import mock

SRC = Path(__file__).resolve().parents[2] / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from model_routing import model_route


EXAMPLE_POLICY = Path(__file__).resolve().parents[2] / "config" / "model_policy.example.json"


class TestModelRoute(unittest.TestCase):
    def test_example_policy_loads_and_maps_roles(self):
        policy = model_route.load_policy(EXAMPLE_POLICY)
        self.assertIn("t3", policy["tiers"])
        self.assertEqual(policy["roles"]["research_synthesis"], "t3")
        self.assertIsNone(policy["privacy"]["p3_fallback"])

    def test_p2_routes_to_first_available_lane(self):
        with (
            mock.patch.object(model_route, "POLICY", EXAMPLE_POLICY),
            mock.patch.object(model_route, "env_for_profile", return_value=({"GEMINI_API_KEY": "dummy"}, ["test"])),
            mock.patch.object(model_route, "auth_providers", return_value=set()),
            mock.patch.object(model_route, "seat_status", return_value={"state": "unknown"}),
            mock.patch.object(model_route, "probe_cache", return_value={}),
        ):
            res = model_route.resolve("t1", None, data_class="P2")
            self.assertEqual(res["provider"], "gemini")
            self.assertEqual(res["model"], "gemini-3.5-flash")

    def test_p3_fails_closed_when_approved_provider_unavailable(self):
        with (
            mock.patch.object(model_route, "POLICY", EXAMPLE_POLICY),
            mock.patch.object(
                model_route,
                "env_for_profile",
                return_value=({"GEMINI_API_KEY": "dummy", "OPENROUTER_API_KEY": "dummy"}, ["test"]),
            ),
            mock.patch.object(model_route, "auth_providers", return_value=set()),
            mock.patch.object(model_route, "seat_status", return_value={"state": "exhausted"}),
            mock.patch.object(model_route, "probe_cache", return_value={}),
            mock.patch.object(model_route, "claude_sub_available", return_value=(False, "not logged in")),
        ):
            res = model_route.resolve("clinical_research", None, data_class="P3")
            self.assertIsNone(res["model"])
            self.assertIsNone(res["provider"])
            self.assertIn("P3:", res["reason"])

    def test_p3_never_falls_back_to_openrouter_even_when_claude_ok_skipped(self):
        with (
            mock.patch.object(model_route, "POLICY", EXAMPLE_POLICY),
            mock.patch.object(model_route, "env_for_profile", return_value=({"GEMINI_API_KEY": "dummy"}, ["test"])),
            mock.patch.object(model_route, "auth_providers", return_value=set()),
            mock.patch.object(model_route, "seat_status", return_value={"state": "ok"}),
            mock.patch.object(model_route, "probe_cache", return_value={}),
            mock.patch.object(model_route, "claude_sub_available", return_value=(False, "missing")),
        ):
            res = model_route.resolve("t3h", None, data_class="P3")
            self.assertIsNone(res["model"])
            for item in res["tried"]:
                self.assertIn(item["provider"], model_route.P3_ALLOWED_PROVIDERS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
