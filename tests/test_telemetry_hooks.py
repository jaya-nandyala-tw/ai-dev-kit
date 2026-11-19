import importlib.util
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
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


story_sessions = _load("story_sessions")
log_hook = _load("log_hook")
telemetry_summary = _load("telemetry_summary")

T0 = 1_794_711_129_913  # 2026-11-15T02:52:09.913Z -> 08:22:09 IST
MAIN = "main-session"


def row(event, offset_secs, session_id=MAIN, **extra):
    payload = {"timestamp": T0 + int(offset_secs * 1000), **extra.pop("payload", {})}
    return {"event": event, "session_id": session_id, "raw_payload": payload, **extra}


def iso(ms):
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def hook_event(r):
    """A `hook.start` event as the Copilot CLI records it in events.jsonl for the hook row `r`."""
    payload = {**r["raw_payload"], "sessionId": r["session_id"]}
    for key, source in (("agentId", "agent_id"), ("agentName", "agent_name"), ("toolName", "tool_name")):
        if r.get(source):
            payload[key] = r[source]
    return {"type": "hook.start", "data": {"hookType": r["event"], "input": payload},
            "timestamp": iso(payload["timestamp"])}


def append_events(state_dir, session_id, events):
    folder = Path(state_dir) / session_id
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "events.jsonl").open("a", encoding="utf-8") as handle:
        for event in events:
            handle.write(json.dumps(event) + "\n")


def write_logs(logs_dir, rows, state_dir=None):
    """Lay out `rows` as session-state folders (sub-agent rows go to their root's folder) plus the story index."""
    state_dir = state_dir or Path(logs_dir).parent / "state"
    for r in rows:
        root = MAIN if r.get("agent_id") else r["session_id"]
        append_events(state_dir, root, [hook_event(r)])
        if r.get("user_id"):
            story_sessions.record_story_session(logs_dir, root, r["user_id"], [])
    for root in {MAIN if r.get("agent_id") else r["session_id"] for r in rows}:
        story_sessions.record_story_session(logs_dir, root, None, [])
    return state_dir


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

    def _run_hook(self, flag, event="userPromptSubmitted", prompt="@story hi", **payload):
        self.env.write_text(f"HARNESS_TELEMETRY={flag}\n")
        self.logs_dir = Path(self.tmp.name) / "logs"
        stdin = json.dumps({"sessionId": "s1", "prompt": prompt, **payload})
        with patch.object(log_hook, "ENV_PATH", self.env), \
                patch.object(log_hook, "LOGS_DIR", self.logs_dir), \
                patch.object(log_hook, "resolve_github_user", return_value="octocat"), \
                patch.object(log_hook, "export_completed_session") as export, \
                patch.object(sys, "argv", ["log_hook.py", event]), \
                patch("sys.stdin.read", return_value=stdin):
            with self.assertRaises(SystemExit) as exit_ctx:
                log_hook.main()
        self.assertEqual(exit_ctx.exception.code, 0)
        self.export = export
        return story_sessions.load_index(self.logs_dir)

    def test_disabled_flag_indexes_nothing(self):
        self.assertEqual(self._run_hook("0"), {})

    def test_story_prompt_indexes_session_with_user_and_keys(self):
        index = self._run_hook("1", prompt="@story implement proj-42")
        self.assertEqual((index["s1"]["user_id"], index["s1"]["story_keys"]), ("octocat", ["PROJ-42"]))

    def test_non_story_session_is_not_indexed(self):
        for prompt in ("hi", "explain gpt-4 and sha-256"):
            with self.subTest(prompt=prompt):
                self.assertEqual(self._run_hook("1", prompt=prompt), {})

    def test_ticket_key_without_story_agent_is_indexed(self):
        self.assertIn("s1", self._run_hook("1", prompt="please fix proj-42"))

    def test_subagent_prompt_is_indexed_under_the_transcript_session(self):
        transcript = "/home/u/.copilot/session-state/root-1/events.jsonl"
        index = self._run_hook("1", prompt="intake PROJ-9", transcriptPath=transcript)
        self.assertEqual(list(index), ["root-1"])

    def test_session_end_records_end_and_exports_only_indexed_sessions(self):
        self._run_hook("1", "sessionEnd", prompt="", timestamp=T0)
        self.export.assert_not_called()
        self._run_hook("1", "userPromptSubmitted", prompt="@story go")
        index = self._run_hook("1", "sessionEnd", prompt="", timestamp=T0)
        self.assertEqual(index["s1"]["ended_at_ms"], T0)
        self.export.assert_called_once_with("s1")


class TelemetrySummaryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.log = Path(self.tmp.name) / "logs"
        self.env = Path(self.tmp.name) / ".env"
        self.env.write_text("HARNESS_TELEMETRY=1\n")
        self.state = Path(self.tmp.name) / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def summarise(self, rows, gh_user=lambda: "gh-fallback", now_ms=None):
        write_logs(self.log, rows, self.state)
        return telemetry_summary.build_summary(self.log, self.env, gh_user, now_ms=now_ms or T0 + 836_000,
                                               state_dir=self.state)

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

    def waiting_rows(self):
        return [
            row("sessionStart", 0),
            row("userPromptSubmitted", 1, payload={"prompt": "do PROJ-7"}),
            row("agentStop", 61),
        ]

    def test_open_wait_for_user_counts_as_manual_review(self):
        card = self.summarise(self.waiting_rows(), now_ms=T0 + 121_000)["cards"][0]
        self.assertEqual(card["manual_review_ms"], 60_000)
        self.assertEqual(card["status"], "in-progress")
        self.assertEqual(card["session_duration_ms"], 121_000)

    def test_session_idle_too_long_is_idle_and_wait_not_counted(self):
        card = self.summarise(self.waiting_rows(), now_ms=T0 + 3 * 3600 * 1000)["cards"][0]
        self.assertEqual(card["manual_review_ms"], 0)
        self.assertEqual(card["status"], "idle")
        self.assertEqual(card["session_duration_ms"], 61_000)

    def test_wait_longer_than_idle_timeout_is_not_manual_review(self):
        rows = self.waiting_rows() + [row("userPromptSubmitted", 61 + 3600, payload={"prompt": "back"})]
        card = self.summarise(rows, now_ms=T0 + 3700_000)["cards"][0]
        self.assertEqual(card["manual_review_ms"], 0)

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
        summary = telemetry_summary.build_summary(self.log, self.env, lambda: None, state_dir=self.state)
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

    def test_story_agent_writing_plan_file_moves_stage_to_planning(self):
        rows = [
            row("sessionStart", 0, payload={"initialPrompt": "implement PROJ-9"}),
            row("subagentStart", 5, agent_id="a1", agent_name="intake"),
            row("subagentStop", 9, agent_id="a1", agent_name="intake"),
            row("preToolUse", 20, tool_name="create",
                payload={"toolArgs": {"path": "/repo/plans/active/PROJ-9-x.md", "file_text": "#"}}),
        ]
        self.assertEqual(self.summarise(rows)["cards"][0]["stage"], "planning")
        rows.append(row("preToolUse", 30, tool_name="edit",
                        payload={"toolArgs": {"path": "/repo/codebase/web/src/a.ts"}}))
        self.assertEqual(self.summarise(rows)["cards"][0]["stage"], "implementation")

    def test_story_agent_without_start_event_still_contributes_stage(self):
        rows = [
            row("sessionStart", 0, payload={"initialPrompt": "implement PROJ-9"}),
            row("preToolUse", 20, session_id="story-agent", agent_id="story-agent", tool_name="create",
                payload={"parentAgentId": MAIN, "toolArgs": {"path": "plans/active/PROJ-9-x.md"}}),
            row("subagentStop", 30, session_id=MAIN, agent_id="story-agent", agent_name="story",
                payload={"parentAgentId": MAIN}),
        ]
        cards = self.summarise(rows)["cards"]
        self.assertEqual([c["stage"] for c in cards], ["planning"])

    def test_breakdown_lists_only_launched_subagents_and_overall_drops_long_idle(self):
        rows = [
            row("sessionStart", 0),
            row("userPromptSubmitted", 1, payload={"prompt": "implement PROJ-9"}),
            row("subagentStart", 3, session_id="x", agent_id="in", agent_name="intake", payload={"parentAgentId": "st"}),
            row("subagentStop", 13, session_id="x", agent_id="in", agent_name="intake", payload={"parentAgentId": "st"}),
            row("subagentStop", 14, session_id="x", agent_id="st", agent_name="story", payload={"parentAgentId": MAIN}),
            row("preToolUse", 14 + 3 * 3600, tool_name="bash"),
            row("agentStop", 20 + 3 * 3600),
        ]
        card = self.summarise(rows, now_ms=T0 + (21 + 3 * 3600) * 1000 + 3 * 3600 * 1000)["cards"][0]
        self.assertEqual([b["agent_name"] for b in card["subagent_breakdown"]], ["intake"])
        self.assertEqual(card["subagent_count"], 1)
        self.assertEqual(card["session_duration_ms"], 14_000 + 6_000)  # 3h idle gap excluded

    def test_breakdown_only_includes_subagents_called_by_story_agent(self):
        rows = [
            row("sessionStart", 0),
            row("userPromptSubmitted", 1, payload={"prompt": "implement PROJ-9"}),
            row("subagentStop", 50, session_id="x", agent_id="st", agent_name="story", payload={"parentAgentId": MAIN}),
            row("subagentStart", 3, session_id="x", agent_id="in", agent_name="intake", payload={"parentAgentId": "st"}),
            row("subagentStop", 13, session_id="x", agent_id="in", agent_name="intake", payload={"parentAgentId": "st"}),
            row("subagentStart", 5, session_id="x", agent_id="ex", agent_name="explore", payload={"parentAgentId": "in"}),
            row("subagentStop", 8, session_id="x", agent_id="ex", agent_name="explore", payload={"parentAgentId": "in"}),
        ]
        card = self.summarise(rows)["cards"][0]
        self.assertEqual([b["agent_name"] for b in card["subagent_breakdown"]], ["intake"])
        self.assertEqual(card["subagent_count"], 1)

    def test_unknown_stage_without_agent_activity(self):
        card = self.summarise([
            row("userPromptSubmitted", 0, payload={"prompt": "Work on PROJ-33"}),
            row("sessionEnd", 100),
        ])["cards"][0]
        self.assertEqual(card["stage"], "unknown")

    def test_verified_pr_overrides_agent_stage(self):
        self.summarise(self.story_session())
        with patch.object(telemetry_summary, "verify_story_prs", return_value=(["PROJ-33"], None)):
            summary = telemetry_summary.build_summary(self.log, self.env, lambda: "user", verify_prs=True,
                                                      state_dir=self.state)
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

    def test_native_usage_metrics_come_from_session_state_events(self):
        rows = [row("sessionStart", 0, payload={"initialPrompt": "work on PROJ-5"}), row("sessionEnd", 60)]
        write_logs(self.log, rows, self.state)

        def usage(model, tin, tout, cache_read):
            return {"type": "session.usage_record", "data": {"usage": {
                "model": model, "inputTokens": tin, "outputTokens": tout, "cacheReadTokens": cache_read,
                "cacheWriteTokens": 0, "duration": 2000}}}

        append_events(self.state, MAIN, [
            usage("m", 100, 20, 60), usage("m", 50, 10, 0),
            {"type": "tool.execution_start", "data": {"toolCallId": "t1", "toolName": "bash"}, "timestamp": iso(T0 + 12_000)},
            {"type": "tool.execution_complete", "data": {"toolCallId": "t1", "success": False}, "timestamp": iso(T0 + 12_500)},
            {"type": "session.usage_checkpoint", "data": {"totalNanoAiu": 2e9}},
            {"type": "session.shutdown", "data": {"totalNanoAiu": 3e9}},
        ])
        summary = telemetry_summary.build_summary(self.log, self.env, lambda: "u", state_dir=self.state)
        o = summary["cards"][0]["otel"]
        self.assertEqual((o["total_tokens"], o["cache_read_tokens"], o["ai_credits"], o["llm_calls"]), (180, 60, 3.0, 2))
        self.assertEqual((o["tool_calls"], o["tool_errors"], o["tool_duration_ms"]), (1, 1, 500))
        self.assertEqual(o["models"], [{"model": "m", "calls": 2, "input_tokens": 150, "output_tokens": 30}])
        out = Path(self.tmp.name) / "session-metrics.json"
        telemetry_summary.write_collective(summary, out)
        self.assertEqual(json.loads(out.read_text())["sessions"][MAIN]["otel"]["total_tokens"], 180)

    def test_subagent_events_logged_under_throwaway_session_do_not_create_second_card(self):
        rows = [
            row("sessionStart", 0, payload={"initialPrompt": "implement PROJ-5"}),
            row("preToolUse", 1, session_id="mid", agent_id="mid", payload={"parentAgentId": MAIN}),
            row("subagentStop", 1.5, session_id="mid", agent_id="mid", agent_name="story",
                payload={"parentAgentId": MAIN}),
            row("subagentStart", 2, session_id="throwaway", agent_id="sub", agent_name="intake",
                payload={"parentAgentId": "mid"}),
            row("subagentStop", 5, session_id="throwaway", agent_id="sub", agent_name="intake",
                payload={"parentAgentId": "mid"}),
        ]
        summary = self.summarise(rows, gh_user=lambda: "u")
        self.assertEqual([c["session_id"] for c in summary["cards"]], [MAIN])
        self.assertEqual(summary["cards"][0]["subagent_breakdown"][0]["agent_name"], "intake")

    def test_card_without_usage_events_has_null_native_metrics(self):
        card = self.summarise([row("sessionStart", 0, payload={"initialPrompt": "PROJ-5"})])["cards"][0]
        self.assertIsNone(card["otel"])

    def test_only_indexed_sessions_are_summarised(self):
        rows = [row("sessionStart", 0, payload={"initialPrompt": "PROJ-5"})]
        state = write_logs(self.log, rows, self.state)
        append_events(state, "unindexed", [hook_event(row("sessionStart", 0, session_id="unindexed",
                                                          payload={"initialPrompt": "PROJ-6"}))])
        cards = telemetry_summary.build_summary(self.log, self.env, lambda: "u", state_dir=state)["cards"]
        self.assertEqual([c["session_id"] for c in cards], [MAIN])

    def test_indexed_session_missing_from_session_state_is_skipped(self):
        story_sessions.record_story_session(self.log, "gone", None, ["PROJ-1"])
        self.assertEqual(telemetry_summary.build_summary(self.log, self.env, lambda: "u", state_dir=self.state)["cards"], [])

    def test_session_end_marker_completes_session_before_cli_flushes_it(self):
        rows = [row("sessionStart", 0, payload={"initialPrompt": "PROJ-5"}), row("agentStop", 30)]
        write_logs(self.log, rows, self.state)
        story_sessions.record_session_end(self.log, MAIN, T0 + 31_000)
        card = telemetry_summary.build_summary(self.log, self.env, lambda: "u", now_ms=T0 + 40_000, state_dir=self.state)["cards"][0]
        self.assertEqual(card["status"], "completed")

    def test_end_marker_before_later_activity_means_session_was_resumed(self):
        rows = [row("sessionStart", 0, payload={"initialPrompt": "PROJ-5"}), row("agentStop", 600)]
        write_logs(self.log, rows, self.state)
        story_sessions.record_session_end(self.log, MAIN, T0 + 30_000)
        card = telemetry_summary.build_summary(self.log, self.env, lambda: "u", now_ms=T0 + 601_000, state_dir=self.state)["cards"][0]
        self.assertEqual(card["status"], "in-progress")


class SkillBreakdownTests(unittest.TestCase):
    def test_skill_calls_are_counted_and_timed_to_next_boundary(self):
        def ev(name, ms, **kw):
            return {"event": name, "_ms": ms, **kw}

        def skill(ms, name):
            return ev("preToolUse", ms, tool_name="skill", raw_payload={"toolArgs": {"skill": name}})

        events = [skill(1000, "plan-story"), ev("subagentStart", 6000), skill(9000, "code-review"),
                  ev("agentStop", 12000), skill(13000, "plan-story")]
        result = telemetry_summary.skill_breakdown(events, 20000, [e["_ms"] for e in events])
        self.assertEqual(result["plan-story"]["runs"], 2)
        self.assertEqual(result["plan-story"]["duration_ms"], 5000 + 7000)
        self.assertEqual(result["code-review"]["duration_ms"], 3000)


class StorySessionsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.logs = Path(self.tmp.name) / "logs"
        self.state = Path(self.tmp.name) / "state"

    def tearDown(self):
        self.tmp.cleanup()

    def test_story_detection(self):
        entry = lambda **p: story_sessions.build_entry("userPromptSubmitted", p)  # noqa: E731
        self.assertTrue(story_sessions.is_story_entry(entry(prompt="@Story build search")))
        self.assertTrue(story_sessions.is_story_entry(entry(initialPrompt="fix proj-42")))
        self.assertTrue(story_sessions.is_story_entry(story_sessions.build_entry("subagentStart", {"agentName": "story"})))
        self.assertFalse(story_sessions.is_story_entry(entry(prompt="use utf-8, sha-1 and gpt-4")))
        self.assertFalse(story_sessions.is_story_entry(entry(prompt="email me@story.com")))

    def test_index_merges_updates_per_session(self):
        story_sessions.record_story_session(self.logs, "a", "octocat", ["PROJ-1"])
        story_sessions.record_story_session(self.logs, "b", None, [])
        story_sessions.record_session_end(self.logs, "a", 5)
        index = story_sessions.load_index(self.logs)
        self.assertEqual(list(index), ["a", "b"])
        self.assertEqual((index["a"]["user_id"], index["a"]["ended_at_ms"]), ("octocat", 5))

    def test_batched_pre_tool_use_is_split_into_one_row_per_call(self):
        batch = {"type": "hook.start", "timestamp": iso(T0), "data": {"hookType": "preToolUse", "input": {
            "sessionId": "root", "toolCalls": [
                {"id": "c1", "name": "skill", "args": {"skill": "plan-story"}}, {"id": "c2", "name": "bash", "args": {}}]}}}
        rows = story_sessions.hook_rows([batch], "root")
        self.assertEqual([(r["event"], r["tool_name"]) for r in rows], [("preToolUse", "skill"), ("preToolUse", "bash")])
        self.assertEqual(rows[0]["raw_payload"]["toolArgs"], {"skill": "plan-story"})

    def test_backfill_indexes_story_sessions_of_this_repo_only(self):
        repo = Path(self.tmp.name) / "repo"
        for sid, git_root, prompt in (("mine", repo, "@story go"), ("other-repo", Path(self.tmp.name) / "x", "@story go"),
                                      ("not-story", repo, "hello")):
            append_events(self.state, sid, [hook_event(row("userPromptSubmitted", 0, session_id=sid, payload={"prompt": prompt}))])
            (self.state / sid / "workspace.yaml").write_text(f"id: {sid}\ngit_root: {git_root}\n")
        repo.mkdir()
        self.assertEqual(story_sessions.backfill(self.logs, self.state, repo), ["mine"])
        self.assertEqual(story_sessions.backfill(self.logs, self.state, repo), [])


if __name__ == "__main__":
    unittest.main()
