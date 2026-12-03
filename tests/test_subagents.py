"""Each subagent's model and effort from config.json's `subagents` (qa_sdet.subagents): precedence per platform and
field, `inherit`, validation that fails fast instead of substituting, and `qa-mem agents`."""

import json
import unittest
from pathlib import Path

from support import Base, cli, core

from qa_sdet import subagents

NO_ENV: dict[str, str] = {}


def resolved(cfg, name="qa-explorer", platform="claude", env=NO_ENV):
    r = subagents.resolve(name, cfg, platform, env)
    return (r.model, r.effort)


class Resolve(unittest.TestCase):
    def test_unconfigured_keeps_the_benchmarked_defaults(self):
        self.assertEqual(resolved({}), ("haiku", "high"))
        self.assertEqual(resolved({}, "qa-mapper"), ("haiku", "high"))
        self.assertEqual(resolved({}, "qa-new"), (None, None))  # a future agent: the platform's own default
        self.assertEqual(resolved({}, platform="pi"), (None, None))  # Pi: the session's model and thinking
        r = subagents.resolve("qa-explorer", {}, "claude", NO_ENV)
        self.assertEqual((r.model_source, r.effort_source, r.errors), ("built-in", "built-in", ()))

    def test_claude_precedence_field_by_field(self):
        cfg = {"subagents": {"defaults": {"effort": "low"}, "qa-explorer": {"model": "opus"}}}
        self.assertEqual(resolved(cfg), ("opus", "low"))
        cfg["subagents"]["claude"] = {"defaults": {"model": "sonnet"}}  # the platform layer over the shared one
        self.assertEqual(resolved(cfg), ("sonnet", "low"))
        cfg["subagents"]["claude"]["qa-explorer"] = {"effort": "max"}
        self.assertEqual(resolved(cfg), ("sonnet", "max"))
        r = subagents.resolve("qa-explorer", cfg, "claude", NO_ENV)
        self.assertEqual(
            (r.model_source, r.effort_source),
            ("subagents.claude.defaults.model", "subagents.claude.qa-explorer.effort"),
        )
        self.assertEqual(resolved(cfg, "qa-mapper"), ("sonnet", "low"))

    def test_pi_precedence_with_the_legacy_keys_between(self):
        cfg = {
            "subagents": {"defaults": {"effort": "low"}, "qa-mapper": {"model": "anthropic/claude-sonnet-5-5"}},
            "pi": {"models": {"mapper": "github-copilot/claude-haiku-4.5"}, "thinking": {"mapper": "minimal"}},
        }
        self.assertEqual(resolved(cfg, "qa-mapper", "pi"), ("github-copilot/claude-haiku-4.5", "minimal"))
        cfg["subagents"]["pi"] = {"defaults": {"model": "inherit"}}  # below the legacy keys
        self.assertEqual(resolved(cfg, "qa-mapper", "pi"), ("github-copilot/claude-haiku-4.5", "minimal"))
        cfg["subagents"]["pi"]["qa-mapper"] = {"model": "anthropic/claude-haiku-5-5", "effort": "off"}
        self.assertEqual(resolved(cfg, "qa-mapper", "pi"), ("anthropic/claude-haiku-5-5", "off"))
        del cfg["pi"]
        cfg["subagents"]["pi"] = {"defaults": {"model": "inherit"}}
        self.assertEqual(resolved(cfg, "qa-mapper", "pi"), (None, "low"))  # pi.defaults over the shared agent entry
        self.assertEqual(resolved(cfg, "qa-mapper", "claude")[0], None)  # an id Claude Code can't take: an error
        self.assertTrue(subagents.resolve("qa-mapper", cfg, "claude", NO_ENV).errors)

    def test_inherit_leaves_a_field_to_the_platform(self):
        cfg = {"subagents": {"qa-explorer": {"model": "inherit", "effort": "INHERIT"}}}
        self.assertEqual(resolved(cfg), (None, None))
        r = subagents.resolve("qa-explorer", cfg, "claude", NO_ENV)
        self.assertEqual((r.model_source, r.errors), ("subagents.qa-explorer.model", ()))

    def test_bad_values_fail_instead_of_falling_back(self):
        cases = {
            "an effort no platform takes": ({"qa-explorer": {"effort": "turbo"}}, "claude", "turbo"),
            "a Pi-only effort on Claude Code": ({"defaults": {"effort": "minimal"}}, "claude", "subagents.pi"),
            "a Pi model id on Claude Code": ({"qa-explorer": {"model": "github-copilot/x"}}, "claude", "subagents.pi"),
            "a full model id on Claude Code": (
                {"qa-explorer": {"model": "claude-sonnet-5-5"}},
                "claude",
                "ANTHROPIC_DEFAULT",
            ),
            "a thinking suffix on a Pi model": ({"pi": {"qa-explorer": {"model": "anthropic/x:high"}}}, "pi", "effort"),
            "a number": ({"qa-explorer": {"effort": 3}}, "claude", "non-empty string"),
            "an empty string": ({"qa-explorer": {"model": " "}}, "pi", "non-empty string"),
            "an entry that is no object": ({"qa-explorer": "haiku"}, "claude", "an object"),
            "a platform section that is no object": ({"claude": []}, "claude", "an object"),
        }
        for why, (block, platform, said) in cases.items():
            with self.subTest(why):
                r = subagents.resolve("qa-explorer", {"subagents": block}, platform, NO_ENV)
                self.assertTrue(r.errors, why)
                self.assertIn(said, " ".join(r.errors))
        self.assertTrue(subagents.resolve("qa-explorer", {"subagents": "haiku"}, "claude", NO_ENV).errors)
        r = subagents.resolve("qa-explorer", {"subagents": {"defaults": {"effort": "minimal"}}}, "pi", NO_ENV)
        self.assertEqual((r.effort, r.errors), ("minimal", ()))  # fine on Pi

    def test_claude_code_env_overrides_leave_their_field_out(self):
        """Claude Code drops `effort` from the Agent tool when CLAUDE_CODE_EFFORT_LEVEL is set (auto and unset too) and
        `model` when CLAUDE_CODE_SUBAGENT_MODEL_FORCE is: the call can't pass them, so none is asked for."""
        for env, want in (
            ({"CLAUDE_CODE_EFFORT_LEVEL": "low"}, ("haiku", None)),
            ({"CLAUDE_CODE_EFFORT_LEVEL": "auto"}, ("haiku", None)),
            ({"CLAUDE_CODE_SUBAGENT_MODEL_FORCE": "1"}, (None, "high")),
            ({"CLAUDE_CODE_EFFORT_LEVEL": "", "CLAUDE_CODE_SUBAGENT_MODEL_FORCE": ""}, ("haiku", "high")),
        ):
            with self.subTest(env=env):
                r = subagents.resolve("qa-explorer", {}, "claude", env)
                self.assertEqual((r.model, r.effort), want)
                self.assertEqual(len(r.warnings), sum(bool(v) for v in env.values()))
        r = subagents.resolve("qa-explorer", {}, "claude", {"CLAUDE_CODE_EFFORT_LEVEL": "low"})
        self.assertEqual(r.effort_source, "CLAUDE_CODE_EFFORT_LEVEL")
        self.assertEqual(subagents.resolve("qa-explorer", {}, "pi", {"CLAUDE_CODE_EFFORT_LEVEL": "low"}).warnings, ())

    def test_a_claude_alias_reaching_pi_fails_at_dispatch_not_in_qa_agent(self):
        cfg = {"subagents": {"qa-mapper": {"model": "sonnet"}}}
        self.assertEqual(resolved(cfg, "qa-mapper"), ("sonnet", "high"))
        r = subagents.resolve("qa-mapper", cfg, "pi", NO_ENV)
        self.assertIn("subagents.pi", " ".join(r.errors))
        cfg["subagents"]["pi"] = {"defaults": {"model": "inherit"}}
        self.assertEqual(subagents.resolve("qa-mapper", cfg, "pi", NO_ENV).errors, ())

    def test_the_agents_are_the_plugins_agent_files(self):
        self.assertEqual(subagents.discover_agents(), ("qa-explorer", "qa-mapper"))
        self.assertEqual(subagents.active_platform({"QA_SDET_HOST": "pi"}), "pi")
        self.assertEqual(subagents.active_platform({}), "claude")


class Payload(unittest.TestCase):
    def test_the_payload_names_the_agent_call_and_refuses_a_bad_config(self):
        cfg = {"subagents": {"qa-mapper": {"model": "sonnet", "effort": "inherit"}}}
        got = subagents.agent_payload("qa-mapper", cfg, "claude", NO_ENV)
        self.assertEqual(
            got,
            {
                "type": "qa-sdet:qa-mapper",
                "model": "sonnet",
                "effort": None,
                "sources": {"model": "subagents.qa-mapper.model", "effort": "subagents.qa-mapper.effort"},
            },
        )
        with self.assertRaisesRegex(core.BadInput, "turbo"):
            subagents.agent_payload("qa-mapper", {"subagents": {"defaults": {"effort": "turbo"}}}, "claude", NO_ENV)


class ValidateConfig(unittest.TestCase):
    def test_fixes_for_this_platform_notes_for_the_rest(self):
        cfg = {
            "subagents": {"defaults": {"effort": "minimal"}, "qa-explorr": {"model": "haiku"}, "qa-mapper": {"x": 1}},
            "pi": {"models": {"explorer": "inherit"}},
        }
        fixes, notes = subagents.validate_config(cfg, "claude", NO_ENV)
        self.assertTrue(fixes and all("minimal" in what for what, _ in fixes), fixes)
        said = " ".join(what for what, _ in notes)
        self.assertIn("qa-explorr", said)
        self.assertIn("qa-explorer", said)  # its close match
        self.assertIn("'x'", said)  # a key no entry reads
        self.assertIn("pi.models", said)  # the old keys still work: move them
        fixes, notes = subagents.validate_config(cfg, "pi", NO_ENV)
        self.assertEqual(fixes, [])
        self.assertIn("Claude Code", " ".join(what for what, _ in notes))  # still wrong on the other platform
        self.assertEqual(subagents.validate_config({}, "claude", NO_ENV), ([], []))
        fixes, _ = subagents.validate_config({"subagents": []}, "claude", NO_ENV)
        self.assertTrue(fixes)  # dispatch would refuse it: doctor says so
        _, notes = subagents.validate_config({}, "claude", {"CLAUDE_CODE_EFFORT_LEVEL": "low"})
        self.assertIn("CLAUDE_CODE_EFFORT_LEVEL", " ".join(what for what, _ in notes))


class AgentsCommand(Base):
    """`qa-mem agents [--platform claude|pi|all] [--json]`: exit 0 when usable, 1 when not (an answer, no failure)."""

    def test_the_effective_settings_and_their_sources(self):
        self.config(subagents={"qa-mapper": {"model": "sonnet"}})
        code, out, err = cli("agents")
        self.assertEqual((code, err), (0, ""))
        self.assertIn("qa-explorer", out)
        self.assertIn("sonnet (subagents.qa-mapper.model)", out)
        code, out, _ = cli("agents", "--platform", "all", "--json")
        rows = json.loads(out)
        self.assertEqual(
            {(r["platform"], r["name"]) for r in rows},
            {(p, a) for p in ("claude", "pi") for a in subagents.discover_agents()},
        )
        self.config(subagents={"defaults": {"effort": "turbo"}})
        code, out, _ = cli("agents")
        self.assertEqual(code, 1)
        self.assertIn("turbo", out)
        self.assertEqual(cli("agents", "--platform", "windows")[0], 2)
        self.assertFalse(Path(core.db_path()).exists())  # no memory DB is opened for it


if __name__ == "__main__":
    unittest.main()
