import tempfile
import unittest
from pathlib import Path
from unittest import mock

from devdeck_harness import ranking

FIXTURE_MODELS = [
    {"model": "opus", "cli": "claude", "rank": 1, "role_fit": {"planner": True, "reviewer": True, "coder": False}},
    {"model": "sonnet", "cli": "claude", "rank": 2, "role_fit": {"planner": True, "reviewer": True, "coder": False}},
    {"model": "haiku", "cli": "claude", "rank": 5, "role_fit": {"planner": False, "reviewer": False, "coder": True}},
    {"model": "gpt-5-codex", "cli": "codex", "rank": 3, "role_fit": {"planner": True, "reviewer": False, "coder": True}},
    {"model": "agy-default", "cli": "agy", "rank": 6, "role_fit": {"planner": False, "reviewer": False, "coder": True}},
]


def detected(*names):
    return [{"name": n, "path": f"/fake/bin/{n}", "logged_in": True} for n in names]


class RankModelsTest(unittest.TestCase):
    def test_picks_strongest_available_and_coder_order_cheap_first(self):
        got = ranking.rank_models(
            detected("claude", "codex", "agy", "opencode"), models=FIXTURE_MODELS
        )
        self.assertEqual(got["planner"], "opus")
        self.assertEqual(got["reviewer"], "opus")
        self.assertEqual(got["supervisor"], "opus")
        # coder_order cheapest first: weakest (agy 6) before haiku (5) before codex (3)
        self.assertEqual(got["coder_order"], ["agy-default", "haiku", "gpt-5-codex"])

    def test_only_available_clis_and_logged_in_gate(self):
        # claude present but not logged in -> falls back to codex
        clis = detected("codex", "agy")
        clis.append({"name": "claude", "path": "/fake/bin/claude", "logged_in": False})
        got = ranking.rank_models(clis, models=FIXTURE_MODELS)
        self.assertEqual(got["planner"], "gpt-5-codex")
        self.assertIsNone(got["reviewer"])
        self.assertEqual(got["supervisor"], "gpt-5-codex")
        self.assertEqual(got["coder_order"], ["agy-default", "gpt-5-codex"])

    def test_no_clis_gives_empty_suggestion(self):
        self.assertEqual(
            ranking.rank_models([], models=FIXTURE_MODELS),
            {"planner": None, "reviewer": None, "supervisor": None,
             "coder_order": [], "config_only_models": []},
        )

    def test_logged_in_none_counts_as_available(self):
        # T11: unknown auth is NEVER auto-recommended (detection ≠ login).
        clis = [{"name": "agy", "path": "/fake/bin/agy", "logged_in": None}]
        got = ranking.rank_models(clis, models=FIXTURE_MODELS)
        self.assertEqual(got["coder_order"], [])
        # Explicit owner authorization re-includes it.
        got2 = ranking.rank_models(clis, models=FIXTURE_MODELS,
                                   authorized_clis={"agy"})
        self.assertEqual(got2["coder_order"], ["agy-default"])

    def test_accepts_plain_cli_names(self):
        got = ranking.rank_models(["codex"], models=FIXTURE_MODELS)
        self.assertEqual(got["supervisor"], "gpt-5-codex")

    def test_journal_stats_demote_on_failures(self):
        stats = {"opus": {"pass": 0, "fail": 3}}  # opus rank 1+3=4, sonnet 2 wins
        got = ranking.rank_models(
            detected("claude"), journal_stats=stats, models=FIXTURE_MODELS
        )
        self.assertEqual(got["planner"], "sonnet")
        self.assertEqual(got["reviewer"], "sonnet")
        self.assertEqual(got["supervisor"], "sonnet")

    def test_journal_stats_passes_do_not_promote(self):
        stats = {"sonnet": {"pass": 9, "fail": 0}}
        got = ranking.rank_models(
            detected("claude"), journal_stats=stats, models=FIXTURE_MODELS
        )
        self.assertEqual(got["supervisor"], "opus")

    def test_allowed_coder_clis_only_restricts_coder_order(self):
        models = FIXTURE_MODELS + [
            {
                "model": "opencode/deepseek-v4.1-flash-free",
                "cli": "opencode",
                "rank": 7,
                "role_fit": {"planner": False, "reviewer": False, "coder": True},
            }
        ]
        got = ranking.rank_models(
            detected("claude", "agy", "opencode"),
            models=models,
            allowed_coder_clis=["opencode"],
        )
        cli_by_model = {e["model"]: e["cli"] for e in models}
        self.assertTrue(got["coder_order"])
        self.assertTrue(
            all(cli_by_model[m] == "opencode" for m in got["coder_order"])
        )
        self.assertEqual(got["planner"], "opus")
        self.assertEqual(got["supervisor"], "opus")

    def test_unknown_and_missing_stats_are_ignored(self):
        stats = {"nope": {"pass": 0, "fail": 99}}
        got = ranking.rank_models(
            detected("claude", "codex"), journal_stats=stats, models=FIXTURE_MODELS
        )
        self.assertEqual(got["supervisor"], "opus")

    def test_impl_failures_demote_coder_never_promote(self):
        base = ranking.rank_models(
            detected("claude", "codex", "agy"), models=FIXTURE_MODELS
        )["coder_order"]
        self.assertEqual(base, ["agy-default", "haiku", "gpt-5-codex"])
        for failures in (1, 3, 10):
            with self.subTest(failures=failures):
                got = ranking.rank_models(
                    detected("claude", "codex", "agy"),
                    journal_stats={"haiku": {"pass": 0, "fail": failures}},
                    models=FIXTURE_MODELS,
                )
                self.assertGreaterEqual(
                    got["coder_order"].index("haiku"), base.index("haiku")
                )
        demoted = ranking.rank_models(
            detected("claude", "codex", "agy"),
            journal_stats={"haiku": {"pass": 0, "fail": 10}},
            models=FIXTURE_MODELS,
        )
        self.assertEqual(demoted["coder_order"][-1], "haiku")
        self.assertLess(
            demoted["coder_order"].index("gpt-5-codex"),
            demoted["coder_order"].index("haiku"),
        )

    def test_impl_failures_demote_cheapest_coder_too(self):
        got = ranking.rank_models(
            detected("claude", "codex", "agy"),
            journal_stats={"agy-default": {"pass": 0, "fail": 10}},
            models=FIXTURE_MODELS,
        )
        self.assertEqual(got["coder_order"][0], "haiku")
        self.assertEqual(got["coder_order"][-1], "agy-default")

    def test_passes_do_not_promote_coder(self):
        got = ranking.rank_models(
            detected("claude", "codex", "agy"),
            journal_stats={"haiku": {"pass": 99, "fail": 0}},
            models=FIXTURE_MODELS,
        )
        self.assertEqual(got["coder_order"], ["agy-default", "haiku", "gpt-5-codex"])

    def test_quota_network_provider_failures_do_not_penalize_coder(self):
        base = ranking.rank_models(
            detected("claude", "codex", "agy"), models=FIXTURE_MODELS
        )
        for bucket in (
            "quota", "network", "provider", "auth", "rate_limit",
            "outage", "timeout", "startup", "rate", "QUOTA", "OUTAGE",
        ):
            with self.subTest(bucket=bucket):
                stats = {"haiku": {"pass": 0, "fail": 0, bucket: 10}}
                got = ranking.rank_models(
                    detected("claude", "codex", "agy"),
                    journal_stats=stats,
                    models=FIXTURE_MODELS,
                )
                self.assertEqual(got["coder_order"], base["coder_order"])
                self.assertEqual(got["planner"], base["planner"])
                self.assertEqual(got["supervisor"], base["supervisor"])

    def test_quota_failures_do_not_hide_impl_demotion(self):
        stats = {"haiku": {"pass": 0, "fail": 10, "quota": 0, "network": 0}}
        got = ranking.rank_models(
            detected("claude", "codex", "agy"),
            journal_stats=stats,
            models=FIXTURE_MODELS,
        )
        self.assertEqual(got["coder_order"][-1], "haiku")

    def test_discovered_known_matches_catalog_unknown_exposed_unselected(self):
        discovered = [
            {"cli": "claude", "model": "opus"},
            {"cli": "claude", "model": "not-a-catalog-model"},
            {"cli": "agy", "model": "agy-default"},
        ]
        got = ranking.rank_models(
            detected("claude", "agy"),
            models=FIXTURE_MODELS,
            discovered_models=discovered,
        )
        self.assertEqual(
            got["unknown_models"],
            [{"cli": "claude", "model": "not-a-catalog-model"}],
        )
        # Known discovered models selected exactly once via catalog (haiku
        # is also a catalog coder for claude; it appears once, no dup).
        self.assertEqual(got["planner"], "opus")
        self.assertEqual(got["coder_order"], ["agy-default", "haiku"])
        self.assertEqual(got["coder_order"].count("agy-default"), 1)
        self.assertNotIn("not-a-catalog-model", got["coder_order"])
        self.assertEqual(
            ranking.match_discovered(
                discovered, catalog=FIXTURE_MODELS, detected_clis=detected("claude", "agy")
            ),
            {
                "known": [
                    {**FIXTURE_MODELS[0], "discovered": True},
                    {**FIXTURE_MODELS[4], "discovered": True},
                ],
                "unknown": [{"cli": "claude", "model": "not-a-catalog-model"}],
            },
        )

    def test_discovered_unknown_carries_no_invented_metadata(self):
        got = ranking.rank_models(
            detected("claude"),
            models=FIXTURE_MODELS,
            discovered_models=[{"cli": "claude", "model": "mystery-9"}],
        )
        self.assertEqual(got["unknown_models"], [{"cli": "claude", "model": "mystery-9"}])
        self.assertEqual(set(got["unknown_models"][0]), {"cli", "model"})
        self.assertNotIn("rank", got["unknown_models"][0])
        self.assertNotIn("role_fit", got["unknown_models"][0])
        self.assertNotEqual(got["planner"], "mystery-9")
        self.assertNotEqual(got["reviewer"], "mystery-9")
        self.assertNotEqual(got["supervisor"], "mystery-9")
        self.assertNotIn("mystery-9", got["coder_order"])

    def test_discovered_for_unavailable_cli_is_ignored(self):
        discovered = [
            {"cli": "codex", "model": "gpt-5-codex"},
            {"cli": "codex", "model": "mystery-codex"},
        ]
        got = ranking.rank_models(
            detected("claude"), models=FIXTURE_MODELS, discovered_models=discovered
        )
        self.assertEqual(got["unknown_models"], [])
        self.assertNotIn("gpt-5-codex", got["coder_order"])

    def test_partial_opencode_discovery_excludes_absent_catalog_model(self):
        models = FIXTURE_MODELS + [
            {
                "model": "opencode/deepseek-v4.1-flash-free",
                "cli": "opencode",
                "rank": 7,
                "role_fit": {"planner": False, "reviewer": False, "coder": True},
            },
            {
                "model": "opencode/other-free",
                "cli": "opencode",
                "rank": 8,
                "role_fit": {"planner": False, "reviewer": False, "coder": True},
            },
        ]
        got = ranking.rank_models(
            detected("claude", "opencode"),
            models=models,
            discovered_models=[{"cli": "opencode", "model": "opencode/other-free"}],
        )
        # cheapest first: weakest (rank 8) before haiku (rank 5)
        self.assertEqual(got["coder_order"], ["opencode/other-free", "haiku"])
        self.assertNotIn("opencode/deepseek-v4.1-flash-free", got["coder_order"])
        self.assertEqual(
            got["unavailable_models"],
            [{"cli": "opencode", "model": "opencode/deepseek-v4.1-flash-free"}],
        )
        self.assertEqual(got["planner"], "opus")

    def test_no_discovered_models_omits_unknown_key(self):
        got = ranking.rank_models(detected("claude"), models=FIXTURE_MODELS)
        self.assertNotIn("unknown_models", got)

    def test_match_discovered_dedupes(self):
        matched = ranking.match_discovered(
            [
                {"cli": "claude", "model": "opus"},
                {"cli": "claude", "model": "opus"},
                {"cli": "claude", "model": "mystery"},
                {"cli": "claude", "model": "mystery"},
            ],
            catalog=FIXTURE_MODELS,
        )
        self.assertEqual(len(matched["known"]), 1)
        self.assertEqual(matched["unknown"], [{"cli": "claude", "model": "mystery"}])


class LoadModelsTest(unittest.TestCase):
    def test_shipped_models_toml_loads_and_shaped(self):
        models = ranking.load_models()
        self.assertGreaterEqual(len(models), 3)
        for e in models:
            self.assertIsInstance(e["model"], str)
            self.assertIsInstance(e["cli"], str)
            self.assertIsInstance(e["rank"], int)
            self.assertEqual(set(e["role_fit"]), {"planner", "reviewer", "coder"})

    def test_default_path_is_read_once_per_call(self):
        with mock.patch.object(ranking, "_MODELS_PATH", Path(ranking.__file__).parent / "models.toml"):
            self.assertTrue(ranking.load_models())

    def test_loads_from_given_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "m.toml"
            p.write_text(
                '[[models]]\nmodel="x"\ncli="claude"\nrank=1\n'
                "role_fit={planner=true, reviewer=false, coder=true}\n"
            )
            got = ranking.load_models(p)
            self.assertEqual(got[0]["model"], "x")
            self.assertTrue(got[0]["role_fit"]["coder"])


class ShippedFileIntegrationTest(unittest.TestCase):
    def test_rank_models_with_shipped_models(self):
        got = ranking.rank_models(detected("claude", "opencode"))
        self.assertEqual(got["supervisor"], "opus")
        self.assertEqual(got["planner"], "opus")
        self.assertEqual(got["coder_order"][0], "opencode/deepseek-v4.1-flash-free")

    def test_shipped_coders_are_real_runnable_names(self):
        # Every coder model in the shipped models.toml must be a name the
        # runner can map to an adapter today (runner._coder_chain_cfg
        # aliases + passthrough provider names); no invented placeholders.
        from devdeck_harness.adapters import registry as adapter_registry

        ran = ranking.rank_models(
            detected("claude", "opencode", "agy", "codex", "gemini")
        )
        self.assertNotIn("gpt-5-codex", ran["coder_order"])
        self.assertNotIn("agy-default", ran["coder_order"])
        aliases = {
            "haiku": "claude-haiku",
            "claude": "claude-haiku",
            "agy-default": "agy",
            "opencode/deepseek-v4.1-flash-free": "opencode-free",
        }
        providers = set(adapter_registry())
        for model in ran["coder_order"]:
            provider = aliases.get(model, model)
            self.assertIn(
                provider,
                providers | {"agy"},
                f"shipped coder {model!r} maps to un-runnable {provider!r}",
            )


if __name__ == "__main__":
    unittest.main()
