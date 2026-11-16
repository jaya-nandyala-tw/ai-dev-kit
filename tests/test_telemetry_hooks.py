import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
HOOKS_DIR = PROJECT_ROOT / ".github" / "hooks"
sys.path.insert(0, str(HOOKS_DIR))


def _load(name):
    spec = importlib.util.spec_from_file_location(name, HOOKS_DIR / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


log_hook = _load("log_hook")
telemetry_summary = _load("telemetry_summary")

T0 = 1_794_711_129_913  # 2026-11-15T02:52:09.913Z -> 08:22:09 IST
MAIN = "main-session"


def row(event, offset_secs, session_id=MAIN, **extra):
    payload = {"timestamp": T0 + int(offset_secs * 1000), **extra.pop("payload", {})}
    return {"event": event, "session_id": session_id, "raw_payload": payload, **extra}


class TelemetryFlagTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = Path(self.tmp.name) / ".env"

    def tearDown(self):
        self.tmp.cleanup()

    def test_enabled_only_when_flag_is_one(self):
        cases = {
            "HARNESS_TELEMETRY=1\n": True,
            'export HARNESS_TELEMETRY="1"  \n': True,
            "HARNESS_TELEMETRY=1 # on\n": True,
            "HARNESS_TELEMETRY=0\n": False,
            "# HARNESS_TELEMETRY=1\n": False,
            "OTHER=1\n": False,
            "HARNESS_TELEMETRY=1\nHARNESS_TELEMETRY=0\n": False,
        }
        for content, expected in cases.items():
            with self.subTest(content=content):
                self.env.write_text(content)
                self.assertEqual(log_hook.telemetry_enabled(self.env), expected)

    def test_missing_env_file_disables(self):
        self.assertFalse(log_hook.telemetry_enabled(self.env))

    def _run_hook(self, flag, event="userPromptSubmitted"):
        self.env.write_text(f"HARNESS_TELEMETRY={flag}\n")
        log_path = Path(self.tmp.name) / "logs" / "copilot-hooks.jsonl"
        stdin = json.dumps({"sessionId": "s1", "prompt": "hi"})
        with patch.object(log_hook, "ENV_PATH", self.env), \
                patch.object(log_hook, "LOG_PATH", log_path), \
                patch.object(log_hook, "resolve_github_user", return_value="octocat"), \
                patch.object(sys, "argv", ["log_hook.py", event]), \
                patch("sys.stdin.read", return_value=stdin):
            with self.assertRaises(SystemExit) as exit_ctx:
                log_hook.main()
        self.assertEqual(exit_ctx.exception.code, 0)
        return log_path

    def test_disabled_flag_writes_nothing(self):
        self.assertFalse(self._run_hook("0").exists())

    def test_enabled_flag_appends_event(self):
        lines = self._run_hook("1").read_text().splitlines()
        self.assertEqual(len(lines), 1)
        entry = json.loads(lines[0])
        self.assertEqual((entry["event"], entry["session_id"]), ("userPromptSubmitted", "s1"))
        self.assertNotIn("user_id", entry)

    def test_session_start_records_gh_user(self):
        entry = json.loads(self._run_hook("1", "sessionStart").read_text())
        self.assertEqual(entry["user_id"], "octocat")
        self.assertTrue(entry["tool_metrics_enabled"])


class TelemetrySummaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "copilot-hooks.jsonl"
        self.env = Path(self.tmp.name) / ".env"
        self.env.write_text("HARNESS_TELEMETRY=1\n")

    def tearDown(self):
        self.tmp.cleanup()

    def summarise(self, rows, gh_user=lambda: "gh-fallback"):
        self.log.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot-json\n")
        return telemetry_summary.build_summary(self.log, self.env, gh_user)

    def story_session(self, end=False):
        rows = [
            row("sessionStart", 0, user_id="keerthanac-0611"),
            row("userPromptSubmitted", 0.5, payload={"prompt": "what are your capabilities?"}),
            row("agentStop", 6),
            row("userPromptSubmitted", 70, payload={"prompt": "Plan the user story, proj-33 for admin"}),
            row("subagentStart", 80, agent_id="a1", agent_name="intake"),
            row("userPromptSubmitted", 80.1, session_id="a1", agent_id="a1", payload={"prompt": "intake PROJ-33"}),
            row("agentStop", 109, session_id="a1", agent_id="a1"),
            row("subagentStop", 110, agent_id="a1", agent_name="intake"),
            row("agentStop", 114),
            row("userPromptSubmitted", 714, payload={"prompt": "answers"}),
            row("subagentStart", 720, agent_id="a2", agent_name="intake"),
            row("subagentStop", 750, agent_id="a2", agent_name="intake"),
            row("subagentStart", 751, agent_id="a3", agent_name="verify"),
            row("subagentStop", 781, agent_id="a3", agent_name="verify"),
            row("agentStop", 790),
            row("userPromptSubmitted", 820, payload={"prompt": "confirmed"}),
        ]
        if end:
            rows.append(row("sessionEnd", 900))
        return rows

    def test_card_metrics(self):
        rows = self.story_session()
        rows.extend([
            row("preToolUse", 830, tool_name="bash", payload={"toolArgs": {"command": "echo hi"}}),
            row("postToolUseFailure", 831, tool_name="bash", payload={"toolArgs": {"command": "echo hi"}, "error": "failed"}),
            row("preToolUse", 832, tool_name="bash", payload={"toolArgs": {"command": "echo hi"}}),
            row("postToolUse", 833, tool_name="bash", payload={"toolArgs": {"command": "echo hi"}}),
        ])
        summary = self.summarise(rows)
        self.assertTrue(summary["enabled"])
        self.assertEqual(len(summary["cards"]), 1)
        card = summary["cards"][0]
        self.assertEqual(card["user_id"], "keerthanac-0611")
        self.assertEqual(card["story_key"], "PROJ-33")
        self.assertEqual(card["story_prompt"], "Plan the user story, proj-33 for admin")
        self.assertEqual(card["prompt_count"], 4)
        self.assertEqual([item["prompt"] for item in card["prompt_history"]], [
            "what are your capabilities?",
            "Plan the user story, proj-33 for admin",
            "answers",
            "confirmed",
        ])
        self.assertEqual(card["status"], "in-progress")
        self.assertEqual(card["session_start_ist"], "2026-11-15 08:22:09 IST")
        self.assertEqual(card["session_end_ist"], "2026-11-15 08:36:02 IST")
        self.assertEqual(card["session_duration_mins"], round(833 / 60, 2))
        self.assertEqual(card["subagent_count"], 2)
        self.assertEqual(card["subagent_breakdown"], [
            {"agent_name": "intake", "runs": 2, "duration_mins": 1.0, "duration_ms": 60000},
            {"agent_name": "verify", "runs": 1, "duration_mins": 0.5, "duration_ms": 30000},
        ])
        self.assertEqual(card["retry_count"], 1)
        self.assertEqual(card["error_count"], 1)
        self.assertNotIn("token_usage", card)
        self.assertNotIn("token_cost", card)
        # Gaps after the story prompt only: 114->714 and 790->820 (the 6->70 gap is pre-story).
        self.assertEqual(card["manual_review_mins"], round(630 / 60, 2))

    def test_retry_requires_same_tool_scope_and_arguments_after_failure(self):
        rows = self.story_session() + [
            row("preToolUse", 830, tool_name="bash", payload={"toolArgs": {"command": "first"}}),
            row("postToolUseFailure", 831, tool_name="bash", payload={"toolArgs": {"command": "first"}}),
            row("preToolUse", 832, tool_name="bash", payload={"toolArgs": {"command": "different"}}),
            row("preToolUse", 833, session_id="other-agent", agent_id="other-agent",
                tool_name="bash", payload={"toolArgs": {"command": "first"}}),
            row("preToolUse", 834, tool_name="bash", payload={"toolArgs": {"command": "first"}}),
        ]

        card = self.summarise(rows)["cards"][0]

        self.assertEqual(card["retry_count"], 1)
        self.assertEqual(card["error_count"], 1)

    def test_subagent_count_uses_unique_agent_ids(self):
        rows = self.story_session()
        duplicate_start = row("subagentStart", 80.5, agent_id="a1", agent_name="intake")
        rows.insert(5, duplicate_start)

        card = self.summarise(rows)["cards"][0]

        self.assertEqual(card["subagent_count"], 2)
        self.assertEqual(card["subagent_breakdown"], [
            {"agent_name": "intake", "runs": 2, "duration_mins": 1.0, "duration_ms": 60000},
            {"agent_name": "verify", "runs": 1, "duration_mins": 0.5, "duration_ms": 30000},
        ])

    def test_session_end_marks_completed(self):
        card = self.summarise(self.story_session(end=True))["cards"][0]
        self.assertEqual(card["status"], "completed")
        self.assertEqual(card["session_duration_mins"], round(820 / 60, 2))
        self.assertEqual(card["session_end_ist"], "2026-11-15 08:35:49 IST")

    def test_delayed_session_closure_does_not_add_idle_time(self):
        rows = self.story_session()
        before_close = self.summarise(rows)["cards"][0]
        rows.append(row("sessionEnd", 12 * 60 * 60))
        after_close = self.summarise(rows)["cards"][0]

        self.assertEqual(after_close["session_duration_mins"], before_close["session_duration_mins"])
        self.assertEqual(after_close["session_end_ist"], before_close["session_end_ist"])
        self.assertEqual(after_close["manual_review_mins"], before_close["manual_review_mins"])
        self.assertEqual(after_close["status"], "completed")

    def test_sessions_without_story_are_skipped_and_user_falls_back_to_gh(self):
        rows = [
            row("sessionStart", 0, session_id="other"),
            row("userPromptSubmitted", 1, session_id="other", payload={"prompt": "use utf-8 and sha-1"}),
            row("sessionStart", 0, session_id="s2"),
            row("userPromptSubmitted", 1, session_id="s2", payload={"prompt": "implement ABC-7"}),
        ]
        cards = self.summarise(rows)["cards"]
        self.assertEqual([c["session_id"] for c in cards], ["s2"])
        self.assertEqual(cards[0]["user_id"], "gh-fallback")

    def test_disabled_flag_reported_and_missing_log_tolerated(self):
        self.env.write_text("HARNESS_TELEMETRY=0\n")
        summary = telemetry_summary.build_summary(self.log, self.env, lambda: None)
        self.assertEqual((summary["enabled"], summary["flag_value"], summary["cards"]), (False, "0", []))

    def test_old_session_without_tool_events_keeps_metrics_unavailable(self):
        card = self.summarise(self.story_session())["cards"][0]
        self.assertIsNone(card["retry_count"])
        self.assertIsNone(card["error_count"])

    def test_summary_deduplicates_stories_across_sessions(self):
        rows = self.story_session()
        rows += [row("userPromptSubmitted", 950, session_id="second",
                     payload={"prompt": "Continue PROJ-33"})]
        summary = self.summarise(rows)
        self.assertEqual(len(summary["cards"]), 2)
        self.assertEqual(summary["story_count"], 1)
        self.assertIsNone(summary["completed_story_count"])

    def test_stage_tracks_latest_recognized_agent_not_highest_stage(self):
        rows = self.story_session()
        for name, stage in [
            ("intake", "intake"), ("Plan", "planning"),
            ("implement", "implementation"), ("code-review", "review"),
            ("story", "review"), ("intake", "intake"),
        ]:
            rows.append(row("subagentStart", 1000 + len(rows),
                            agent_id=f"agent-{len(rows)}", agent_name=name))
            card = self.summarise(rows)["cards"][0]
            self.assertEqual(card["stage"], stage)

    def test_unknown_stage_without_agent_activity(self):
        card = self.summarise([
            row("userPromptSubmitted", 0, payload={"prompt": "Work on PROJ-33"}),
            row("sessionEnd", 100),
        ])["cards"][0]
        self.assertEqual(card["stage"], "unknown")

    def test_verified_pr_overrides_agent_stage(self):
        self.summarise(self.story_session())
        with patch.object(telemetry_summary, "verify_story_prs", return_value=(["PROJ-33"], None)):
            summary = telemetry_summary.build_summary(self.log, self.env, lambda: "user", verify_prs=True)
        self.assertEqual(summary["cards"][0]["stage"], "pr")

    def test_pr_verification_matches_title_and_branch_and_deduplicates(self):
        root = Path(self.tmp.name)
        (root / "config").mkdir()
        (root / "config/repos.json").write_text(json.dumps({
            "github": {"org": "example"}, "repos": [{"name": "frontend"}, {"name": "backend"}],
        }))
        pages = [[
            {"title": "Implement PROJ-33", "head": {"ref": "feature/admin"}},
            {"title": "Changes", "head": {"ref": "feature/PROJ-34-admin"}},
            {"title": "PROJ-330 unrelated", "head": {"ref": "unrelated"}},
        ]]
        with patch.object(telemetry_summary.subprocess, "run") as run:
            run.return_value.stdout = json.dumps(pages)
            completed, error = telemetry_summary.verify_story_prs({"PROJ-33", "PROJ-34"}, root)
        self.assertEqual(completed, ["PROJ-33", "PROJ-34"])
        self.assertIsNone(error)
        self.assertEqual(run.call_count, 2)

    def test_pr_verification_failure_is_explicit(self):
        with patch.object(telemetry_summary.subprocess, "run", side_effect=OSError("gh unavailable")):
            completed, error = telemetry_summary.verify_story_prs({"PROJ-33"}, Path(self.tmp.name))
        self.assertEqual(completed, [])
        self.assertIn("Could not verify story PRs", error)


if __name__ == "__main__":
    unittest.main()
