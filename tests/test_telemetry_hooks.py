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


session_store = _load("session_store")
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
        return log_path.parent / "active" / "s1" / "hooks.jsonl"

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

    def summarise(self, rows, gh_user=lambda: "gh-fallback", now_ms=None):
        self.log.write_text("\n".join(json.dumps(r) for r in rows) + "\nnot-json\n")
        return telemetry_summary.build_summary(self.log, self.env, gh_user, now_ms=now_ms or T0 + 836_000)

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

    def test_otel_spans_merge_into_session_card_and_collective_json(self):
        log = Path(self.tmp.name) / "hooks.jsonl"
        log.write_text("\n".join(json.dumps(r) for r in [
            row("sessionStart", 0, payload={"initialPrompt": "work on PROJ-5"}),
            row("sessionEnd", 60),
        ]), encoding="utf-8")
        spans = [
            {"type": "span", "name": "chat m", "startTime": [10, 0], "endTime": [12, 0], "status": {"code": 0},
             "attributes": {"gen_ai.operation.name": "chat", "gen_ai.conversation.id": MAIN,
                            "gen_ai.request.model": "m", "gen_ai.usage.input_tokens": 100,
                            "gen_ai.usage.output_tokens": 20, "github.copilot.nano_aiu": 2e9}},
            {"type": "span", "name": "execute_tool bash", "startTime": [12, 0], "endTime": [12, 500000000],
             "status": {"code": 2},
             "attributes": {"gen_ai.operation.name": "execute_tool", "gen_ai.conversation.id": MAIN,
                            "gen_ai.tool.name": "bash"}},
            {"type": "metric", "name": "ignored"},
        ]
        otel = Path(self.tmp.name) / "copilot-otel.jsonl"
        otel.write_text("\n".join(json.dumps(x) for x in spans), encoding="utf-8")
        env = Path(self.tmp.name) / ".env"
        env.write_text("HARNESS_TELEMETRY=1\n")
        summary = telemetry_summary.build_summary(log, env, gh_user=lambda: "u")
        o = summary["cards"][0]["otel"]
        self.assertEqual((o["total_tokens"], o["ai_credits"], o["llm_calls"]), (120, 2.0, 1))
        self.assertEqual((o["tool_calls"], o["tool_errors"], o["tool_duration_ms"]), (1, 1, 500))
        out = Path(self.tmp.name) / "session-metrics.json"
        telemetry_summary.write_collective(summary, out)
        self.assertEqual(json.loads(out.read_text())["sessions"][MAIN]["otel"]["total_tokens"], 120)

    def test_subagent_events_logged_under_throwaway_session_do_not_create_second_card(self):
        log = Path(self.tmp.name) / "hooks.jsonl"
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
        log.write_text("\n".join(json.dumps(r) for r in rows), encoding="utf-8")
        summary = telemetry_summary.build_summary(log, Path(self.tmp.name) / ".env", gh_user=lambda: "u")
        self.assertEqual([c["session_id"] for c in summary["cards"]], [MAIN])
        self.assertEqual(summary["cards"][0]["subagent_breakdown"][0]["agent_name"], "intake")

    def test_card_without_otel_data_is_null(self):
        log = Path(self.tmp.name) / "hooks.jsonl"
        log.write_text(json.dumps(row("sessionStart", 0, payload={"initialPrompt": "PROJ-5"})), encoding="utf-8")
        summary = telemetry_summary.build_summary(log, Path(self.tmp.name) / ".env", gh_user=lambda: "u")
        self.assertIsNone(summary["cards"][0]["otel"])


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


class SessionStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.logs = Path(self.tmp.name) / "logs"

    def tearDown(self):
        self.tmp.cleanup()

    def entry(self, event, session_id, agent_id=None, parent=None, **extra):
        payload = {"timestamp": T0}
        if parent:
            payload["parentAgentId"] = parent
        return {"event": event, "session_id": session_id, "agent_id": agent_id, "raw_payload": payload, **extra}

    def test_subagent_events_land_in_root_session_dir_and_session_end_moves_it(self):
        store = session_store
        store.append_event(self.logs, self.entry("sessionStart", "root"))
        store.append_event(self.logs, self.entry("preToolUse", "mid", "mid", parent="root"))
        store.append_event(self.logs, self.entry("subagentStart", "throwaway", "sub", parent="mid"))
        self.assertEqual([p.parent.name for p in store.session_files(self.logs, "hooks.jsonl")], ["root"])
        self.assertEqual(len((self.logs / "active" / "root" / "hooks.jsonl").read_text().splitlines()), 3)
        self.assertFalse((self.logs / "active" / "throwaway").exists())

        store.append_event(self.logs, self.entry("sessionEnd", "root"))
        store.complete_session(self.logs, "root")
        self.assertFalse((self.logs / "active" / "root").exists())
        self.assertTrue((self.logs / "completed" / "root" / "hooks.jsonl").exists())
        self.assertEqual(store.session_state(self.logs, "root"), "completed")

    def test_new_event_reopens_completed_session(self):
        store = session_store
        store.append_event(self.logs, self.entry("sessionStart", "root"))
        store.complete_session(self.logs, "root")
        store.append_event(self.logs, self.entry("userPromptSubmitted", "root"))
        self.assertEqual(store.session_state(self.logs, "root"), "active")
        self.assertFalse((self.logs / "completed" / "root").exists())

    def test_events_without_any_id_are_unassigned_and_never_completed(self):
        store = session_store
        store.append_event(self.logs, self.entry("sessionEnd", None))
        self.assertEqual(store.session_files(self.logs, "hooks.jsonl"), [])
        self.assertIsNone(store.complete_session(self.logs, "_unassigned"))

    def test_otel_spool_is_split_by_session_incrementally(self):
        store = session_store
        store.append_event(self.logs, self.entry("subagentStart", "x", "sub", parent="root"))
        spool = self.logs / "otel-spool"
        spool.mkdir(parents=True)

        def span(cid):
            return json.dumps({"type": "span", "attributes": {"gen_ai.conversation.id": cid}})

        (spool / "a.jsonl").write_text("\n".join([span("root"), span("sub"), json.dumps({"type": "metric"}), span("other")]) + "\n" + span("root"))
        self.assertEqual(store.sync_otel(self.logs), 3)  # partial trailing line is held back
        with (spool / "a.jsonl").open("a") as handle:
            handle.write("\n")
        self.assertEqual(store.sync_otel(self.logs), 1)
        self.assertEqual(store.sync_otel(self.logs), 0)  # idempotent
        self.assertEqual(len((self.logs / "active" / "root" / "otel.jsonl").read_text().splitlines()), 3)
        self.assertEqual(len((self.logs / "active" / "other" / "otel.jsonl").read_text().splitlines()), 1)

    def test_migrate_legacy_splits_and_completes_ended_sessions(self):
        store = session_store
        self.logs.mkdir()
        rows = [
            self.entry("sessionStart", "done"), self.entry("sessionEnd", "done"),
            self.entry("sessionStart", "live"),
            self.entry("subagentStart", "t", "sub", parent="live"),
        ]
        (self.logs / "copilot-hooks.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
        self.assertEqual(store.migrate_legacy(self.logs), {"events": 4, "sessions": 2})
        self.assertEqual(store.session_state(self.logs, "done"), "completed")
        self.assertEqual(store.session_state(self.logs, "live"), "active")
        self.assertFalse((self.logs / "copilot-hooks.jsonl").exists())

    def test_summary_reads_active_and_completed_sessions(self):
        store = session_store
        env = Path(self.tmp.name) / ".env"
        env.write_text("HARNESS_TELEMETRY=1\n")
        for sid, done in (("s-done", True), ("s-live", False)):
            store.append_event(self.logs, row("sessionStart", 0, session_id=sid, payload={"initialPrompt": "PROJ-1"}))
            if done:
                store.complete_session(self.logs, sid)
        cards = telemetry_summary.build_summary(self.logs / "copilot-hooks.jsonl", env, lambda: "u", now_ms=T0 + 1000)["cards"]
        self.assertEqual({c["session_id"]: c["log_state"] for c in cards}, {"s-done": "completed", "s-live": "active"})


if __name__ == "__main__":
    unittest.main()
