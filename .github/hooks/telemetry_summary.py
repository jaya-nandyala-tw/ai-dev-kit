#!/usr/bin/env python3
"""Summarise the per-session hook/OTEL logs (logs/active, logs/completed) into one telemetry card per user-story session.

Usage:
  python3 .github/hooks/telemetry_summary.py          # human-readable cards
  python3 .github/hooks/telemetry_summary.py --json   # JSON consumed by onboarding-ui

Metric definitions:
  * Session start      - the session's sessionStart event (else its earliest event).
  * Session end        - the last activity event, excluding idle time before sessionEnd.
  * Overall execution  - session end minus session start.
  * Sub-agents         - subagentStart/subagentStop pairs whose parent is the session.
  * Skills             - `skill` tool calls; time is estimated (call to the next sub-agent start,
                         agent stop, prompt or skill call) because skills emit no start/stop events.
  * Manual review time - gaps between the main agent stopping and the user's next prompt,
                         counted from the first prompt that mentions the story onward.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
import re
import subprocess
import sys
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import session_store  # noqa: E402
from log_hook import (  # noqa: E402
    ENV_PATH, LOG_PATH, TELEMETRY_FLAG, read_env_value, resolve_github_user, telemetry_enabled,
)

# Waiting longer than this for the user means they walked away: the wait is not counted as manual
# review and an unfinished session is shown as idle instead of in progress.
IDLE_TIMEOUT_MS = 30 * 60 * 1000
OTEL_FILE_NAME = "copilot-otel.jsonl"
OTEL_PATH = LOG_PATH.parent / OTEL_FILE_NAME
SESSION_METRICS_PATH = LOG_PATH.parent / "session-metrics.json"
IST = timezone(timedelta(hours=5, minutes=30), name="IST")
STORY_KEY_RE = re.compile(r"\b([A-Za-z]{2,10}[0-9]*-\d+)\b")
# Hyphenated tokens that look like ticket keys but aren't.
NON_STORY_PREFIXES = frozenset({
    "UTF", "SHA", "GPT", "ISO", "PEP", "RFC", "TLS", "SSL", "HTTP", "MD", "ES", "PY", "PYTHON",
    "NODE", "CLAUDE", "SONNET", "OPUS", "HAIKU", "LLAMA", "STEP", "TASK", "PHASE", "OPTION",
})
AGENT_STAGES = {
    "intake": "intake",
    "plan": "planning",
    "plan-story": "planning",
    "implement": "implementation",
    "verify": "review",
    "code-review": "review",
    "review": "review",
    "security-review": "review",
}


STAGE_ORDER = {"unknown": 0, "intake": 1, "planning": 2, "implementation": 3, "review": 4, "pr": 5}
FILE_WRITE_TOOLS = frozenset({"create", "edit", "write", "write_file", "str_replace_editor", "apply_patch"})


def _tool_args(event: dict) -> dict:
    payload = event.get("raw_payload") or {}
    args = payload.get("toolArgs", payload.get("tool_args", payload.get("toolInput", {})))
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except json.JSONDecodeError:
            return {}
    return args if isinstance(args, dict) else {}


def stage_from_tool(event: dict) -> str | None:
    """Work done directly by the story agent: writing a plan, or changing code, or invoking a stage skill."""
    if event["event"] not in ("preToolUse", "postToolUse"):
        return None
    tool = str(event.get("tool_name") or "").lower()
    args = _tool_args(event)
    if tool == "bash":
        command = str(args.get("command") or "")
        if re.search(r"\bgit\s+(commit|push)\b|\bgh\s+pr\s+(create|edit)\b", command):
            return "pr"
    if tool == "skill":
        return AGENT_STAGES.get(str(args.get("skill", "")).lower())
    if tool in FILE_WRITE_TOOLS:
        path = str(args.get("path") or args.get("file_path") or args.get("filePath") or "").replace("\\", "/")
        if "/plans/" in f"/{path}" or path.startswith("plans/"):
            return "planning"
        if "/codebase/" in f"/{path}":
            return "implementation"
    return None


def active_between(start: int, end: int, times: list[int]) -> int:
    """Time in [start, end] with idle gaps (longer than IDLE_TIMEOUT_MS between events) removed."""
    points = sorted({start, end} | {t for t in times if start <= t <= end})
    return sum(b - a for a, b in zip(points, points[1:]) if b - a <= IDLE_TIMEOUT_MS)


SKILL_BOUNDARY_EVENTS = ("subagentStart", "agentStop", "userPromptSubmitted")


def skill_breakdown(events: list[dict], end_ms: int, event_times: list[int]) -> "OrderedDict[str, dict]":
    """Skills run inside their caller's session and emit no start/stop events, so each skill's time is
    estimated: from its `skill` tool call to the next sub-agent start, agent stop, user prompt or skill call."""
    calls = []
    for event in sorted(events, key=lambda row: row["_ms"]):
        if event["event"] != "preToolUse":
            continue
        payload = event.get("raw_payload") or {}
        if str(event.get("tool_name") or payload.get("toolName") or "").lower() != "skill":
            continue
        args = payload.get("toolArgs", payload.get("tool_args", {}))
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except ValueError:
                args = {}
        name = str((args or {}).get("skill") or "").strip()
        if name:
            calls.append((name, event["_ms"]))

    boundaries = sorted(
        {e["_ms"] for e in events if e["event"] in SKILL_BOUNDARY_EVENTS} | {ms for _, ms in calls}
    )
    result: "OrderedDict[str, dict]" = OrderedDict()
    for name, started in calls:
        ended = next((b for b in boundaries if b > started), end_ms)
        entry = result.setdefault(name, {"skill_name": name, "runs": 0, "duration_ms": 0})
        entry["runs"] += 1
        entry["duration_ms"] += active_between(started, max(ended, started), event_times)
    return result


def infer_stage(events: list[dict]) -> str:
    stage = "unknown"
    for event in sorted(events, key=lambda row: row["_ms"]):
        if event["event"] in ("subagentStart", "subagentStop"):
            payload = event.get("raw_payload") or {}
            name = event.get("agent_name") or payload.get("agentName") or payload.get("agentType") or ""
            stage = AGENT_STAGES.get(name.lower()) or stage
        else:
            # Status edits to the plan file after work has started must not move the stage backwards.
            signal = stage_from_tool(event)
            if signal and STAGE_ORDER[signal] >= STAGE_ORDER.get(stage, 0):
                stage = signal
    return stage


def story_keys_in(text: str) -> list[str]:
    keys = []
    for match in STORY_KEY_RE.finditer(text or ""):
        key = match.group(1).upper()
        if key.split("-", 1)[0] not in NON_STORY_PREFIXES and key not in keys:
            keys.append(key)
    return keys


def event_ms(row: dict) -> int | None:
    ts = (row.get("raw_payload") or {}).get("timestamp")
    if isinstance(ts, (int, float)):
        return int(ts)
    for value in (ts, row.get("logged_at")):
        if isinstance(value, str):
            try:
                return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)
            except ValueError:
                continue
    return None


def to_ist(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=IST).strftime("%Y-%m-%d %H:%M:%S IST")


def mins(ms: int) -> float:
    return round(ms / 60000, 2)


def load_rows(*log_paths: Path) -> list[dict]:
    rows = []
    for log_path in log_paths:
        try:
            lines = log_path.read_text(encoding="utf-8").splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(row, dict) and (ms := event_ms(row)) is not None:
                row["_ms"] = ms
                rows.append(row)
    rows.sort(key=lambda r: r["_ms"])
    return rows


def prompt_of(row: dict) -> str:
    payload = row.get("raw_payload") or {}
    return payload.get("prompt") or payload.get("initialPrompt") or ""


def verify_story_prs(story_keys: set[str], root: Path) -> tuple[list[str], str | None]:
    if not story_keys:
        return [], None
    try:
        config = json.loads((root / "config/repos.json").read_text(encoding="utf-8"))
        repositories = set()
        for repo in config["repos"]:
            name = repo["name"]
            if re.fullmatch(r"[\w.-]+/[\w.-]+", name):
                repositories.add(name)
                continue
            org = config.get("github", {}).get("org", "")
            if re.fullmatch(r"[\w.-]+", org):
                repositories.add(f"{org}/{name}")
                continue
            remote = subprocess.run(
                ["git", "-C", str(root / "codebase" / name), "remote", "get-url", "origin"],
                capture_output=True, text=True, timeout=5, check=True,
            ).stdout.strip()
            match = re.fullmatch(r"(?:git@github\.com:|https://github\.com/)([\w.-]+/[\w.-]+?)(?:\.git)?/?", remote)
            if not match:
                raise ValueError(f"Cannot resolve GitHub repository for {name}; configure github.org.")
            repositories.add(match.group(1))
        if not repositories:
            raise ValueError("No repositories configured in config/repos.json.")
        completed = set()
        for repository in sorted(repositories):
            result = subprocess.run(
                ["gh", "api", "--paginate", "--slurp",
                 f"repos/{repository}/pulls?state=all&per_page=100"],
                capture_output=True, text=True, timeout=30, check=True,
            )
            for page in json.loads(result.stdout):
                for pr in page:
                    text = f"{pr['title']} {pr['head']['ref']}"
                    completed.update(story_keys.intersection(story_keys_in(text)))
        return sorted(completed), None
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        detail = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) else str(exc)
        return [], f"Could not verify story PRs: {detail}"


def prompt_history_for(events: list[dict]) -> list[dict]:
    prompts = [
        {"timestamp_ist": to_ist(event["_ms"]), "prompt": prompt_of(event).strip()}
        for event in events
        if event["event"] == "userPromptSubmitted" and prompt_of(event).strip()
    ]
    if prompts:
        return prompts
    initial_prompts = [
        {"timestamp_ist": to_ist(event["_ms"]), "prompt": prompt_of(event).strip()}
        for event in events
        if event["event"] == "sessionStart" and prompt_of(event).strip()
    ]
    return initial_prompts


def summarise_session(session_id: str, events: list[dict], by_session: dict, fallback_user,
                      now_ms: int | None = None, descendant_ids: set[str] = frozenset()) -> dict | None:
    now_ms = now_ms if now_ms is not None else int(datetime.now(timezone.utc).timestamp() * 1000)
    prompts = [e for e in events if e["event"] == "userPromptSubmitted"]
    if not prompts:
        prompts = [e for e in events if e["event"] == "sessionStart" and prompt_of(e)]

    keys: list[str] = []
    story_prompt_row = None
    for row in prompts:
        found = story_keys_in(prompt_of(row))
        if found and story_prompt_row is None:
            story_prompt_row = row
        keys.extend(k for k in found if k not in keys)

    subagent_starts_by_id: "OrderedDict[str, dict]" = OrderedDict()
    for event in events:
        if event["event"] == "subagentStart" and event.get("agent_id"):
            subagent_starts_by_id.setdefault(event["agent_id"], event)
    subagent_starts = list(subagent_starts_by_id.values())
    subagent_ids = {e["agent_id"] for e in subagent_starts}
    if story_prompt_row is None:
        # Fall back to prompts the main agent handed to its sub-agents (e.g. @story -> @intake).
        for agent_id in subagent_ids:
            for row in by_session.get(agent_id, []):
                if row["event"] == "userPromptSubmitted" and (found := story_keys_in(prompt_of(row))):
                    story_prompt_row = story_prompt_row or row
                    keys.extend(k for k in found if k not in keys)
    if story_prompt_row is None:
        return None

    # The key may only arrive in a later reply; an earlier "@story ..." prompt is the real request.
    title_row = next((r for r in prompts if r["_ms"] <= story_prompt_row["_ms"] and "@story" in prompt_of(r).lower()), story_prompt_row)
    prompt_history = prompt_history_for(events)
    all_events = events + [r for a in subagent_ids | set(descendant_ids) for r in by_session.get(a, [])]
    start_row = next((e for e in events if e["event"] == "sessionStart"), None)
    end_row = next((e for e in reversed(events) if e["event"] == "sessionEnd"), None)
    start_ms = start_row["_ms"] if start_row else min(e["_ms"] for e in all_events)
    end_ms = max(
        (e["_ms"] for e in all_events if e["event"] != "sessionEnd"),
        default=start_ms,
    )

    event_times = [e["_ms"] for e in all_events if e["event"] != "sessionEnd"]
    stops = {e["agent_id"]: e for e in events if e["event"] == "subagentStop" and e.get("agent_id")}
    breakdown: "OrderedDict[str, dict]" = OrderedDict()
    story_agent_ids = {
        e["agent_id"] for e in all_events
        if e["event"] in ("subagentStart", "subagentStop") and e.get("agent_id")
        and str(e.get("agent_name") or (e.get("raw_payload") or {}).get("agentType") or "").lower() == "story"
    }

    def launched_by_story(start: dict) -> bool:
        """Only sub-agents the story agent called count (parent is the story agent, or the main session
        when @story is the main agent); helpers spawned by other sub-agents are excluded."""
        payload = start.get("raw_payload") or {}
        parent = payload.get("parentAgentId") or payload.get("parent_agent_id")
        name = str(start.get("agent_name") or payload.get("agentType") or "").lower()
        return name != "story" and (not parent or parent in story_agent_ids or parent == session_id)

    for start in filter(launched_by_story, subagent_starts):
        stop = stops.get(start["agent_id"])
        duration = active_between(start["_ms"], stop["_ms"] if stop else end_ms, event_times)
        name = start.get("agent_name") or (start.get("raw_payload") or {}).get("agentType") or "unknown"
        entry = breakdown.setdefault(name, {"agent_name": name, "runs": 0, "duration_ms": 0})
        entry["runs"] += 1
        entry["duration_ms"] += duration

    skills = skill_breakdown(all_events, end_ms, event_times)

    pending_failures: Counter[tuple[str, str, str]] = Counter()
    retry_count = 0
    error_count = 0
    for event in sorted(all_events, key=lambda row: row["_ms"]):
        payload = event.get("raw_payload") or {}
        tool_name = str(event.get("tool_name") or payload.get("toolName") or payload.get("tool_name") or "")
        if not tool_name:
            continue
        tool_args = payload.get("toolArgs", payload.get("tool_args", payload.get("toolInput", "")))
        if not isinstance(tool_args, str):
            tool_args = json.dumps(tool_args, sort_keys=True, separators=(",", ":"))
        scope = str(event.get("agent_id") or event.get("session_id") or session_id)
        signature = (scope, tool_name, tool_args)
        if event["event"] == "preToolUse":
            if pending_failures[signature]:
                retry_count += 1
                pending_failures[signature] -= 1
        elif event["event"] == "postToolUseFailure":
            error_count += 1
            pending_failures[signature] += 1
        elif event["event"] == "postToolUse":
            pending_failures[signature] = 0

    tool_metrics_available = any(
        event.get("tool_metrics_enabled")
        or (event.get("raw_payload") or {}).get("tool_metrics_enabled")
        for event in events
    ) or any(
        event["event"] in ("preToolUse", "postToolUse", "postToolUseFailure")
        for event in all_events
    )

    review_ms = 0
    main_flow = [e for e in events if e["event"] in ("agentStop", "userPromptSubmitted")]
    for prev, nxt in zip(main_flow, main_flow[1:]):
        gap = nxt["_ms"] - prev["_ms"]
        if (prev["event"] == "agentStop" and nxt["event"] == "userPromptSubmitted"
                and nxt["_ms"] > story_prompt_row["_ms"] and gap <= IDLE_TIMEOUT_MS):
            review_ms += gap

    # The agent has stopped and is waiting on the user right now: count the open wait while it is
    # still within the idle timeout.
    last_activity_ms = end_ms
    waiting_for_user = False
    if main_flow and not end_row and main_flow[-1]["event"] == "agentStop" and main_flow[-1]["_ms"] > story_prompt_row["_ms"]:
        open_wait = now_ms - main_flow[-1]["_ms"]
        if 0 <= open_wait <= IDLE_TIMEOUT_MS:
            review_ms += open_wait
            waiting_for_user = True
            end_ms = max(end_ms, now_ms)
    # Overall execution is active time only: gaps longer than the idle timeout (user walked away) are dropped.
    points = sorted({e["_ms"] for e in all_events if e["event"] != "sessionEnd"} | {start_ms, end_ms})
    active_session_ms = sum(b - a for a, b in zip(points, points[1:]) if b - a <= IDLE_TIMEOUT_MS)
    if end_row:
        status = "completed"
    elif waiting_for_user or now_ms - last_activity_ms <= IDLE_TIMEOUT_MS:
        status = "in-progress"
    else:
        status = "idle"

    user_id = next((e.get("user_id") for e in events if e.get("user_id")), None)
    return {
        "session_id": session_id,
        "user_id": user_id or fallback_user() or "unknown",
        "story_key": keys[0],
        "story_keys": keys,
        "story_prompt": prompt_of(title_row).strip(),
        "prompt_count": len(prompt_history),
        "prompt_history": prompt_history,
        "status": status,
        "stage": infer_stage(all_events),
        "session_start_ist": to_ist(start_ms),
        "session_end_ist": to_ist(end_ms),
        "session_start_ms": start_ms,
        "session_duration_mins": mins(active_session_ms),
        "session_duration_ms": active_session_ms,
        "subagent_count": len(breakdown),
        "subagent_breakdown": [
            {"agent_name": b["agent_name"], "runs": b["runs"],
             "duration_mins": mins(b["duration_ms"]), "duration_ms": b["duration_ms"]}
            for b in breakdown.values()
        ],
        "skill_count": len(skills),
        "skill_breakdown": [
            {"skill_name": b["skill_name"], "runs": b["runs"],
             "duration_mins": mins(b["duration_ms"]), "duration_ms": b["duration_ms"]}
            for b in skills.values()
        ],
        "manual_review_mins": mins(review_ms),
        "manual_review_ms": review_ms,
        "retry_count": retry_count if tool_metrics_available else None,
        "error_count": error_count if tool_metrics_available else None,
    }


def _span_ms(span: dict) -> float:
    try:
        (s0, n0), (s1, n1) = span["startTime"], span["endTime"]
        return max(0.0, (s1 - s0) * 1000 + (n1 - n0) / 1e6)
    except (KeyError, TypeError, ValueError):
        return 0.0


def load_otel_sessions(*otel_paths: Path) -> dict[str, dict]:
    """Aggregate CLI-native OTEL spans per gen_ai.conversation.id."""
    sessions: dict[str, dict] = {}
    lines_iter = (
        line for path in otel_paths if path.exists()
        for line in path.read_text(encoding="utf-8").splitlines()
    )
    for line in lines_iter:
        try:
            span = json.loads(line)
        except json.JSONDecodeError:
            continue
        if span.get("type") != "span":
            continue
        attrs = span.get("attributes") or {}
        sid = attrs.get("gen_ai.conversation.id")
        if not sid:
            continue
        agg = sessions.setdefault(sid, {
            "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0,
            "ai_credits": 0.0, "llm_calls": 0, "llm_duration_ms": 0.0, "tool_calls": 0, "tool_errors": 0,
            "tool_duration_ms": 0.0, "agent_invocations": 0, "models": {}, "tools": {},
        })
        op = attrs.get("gen_ai.operation.name")
        if op == "chat":
            model = attrs.get("gen_ai.request.model") or "unknown"
            m = agg["models"].setdefault(model, {"calls": 0, "input_tokens": 0, "output_tokens": 0})
            tin, tout = attrs.get("gen_ai.usage.input_tokens") or 0, attrs.get("gen_ai.usage.output_tokens") or 0
            m["calls"] += 1
            m["input_tokens"] += tin
            m["output_tokens"] += tout
            agg["llm_calls"] += 1
            agg["input_tokens"] += tin
            agg["output_tokens"] += tout
            agg["cache_read_tokens"] += attrs.get("gen_ai.usage.cache_read.input_tokens") or 0
            agg["cache_write_tokens"] += attrs.get("gen_ai.usage.cache_write.input_tokens") or 0
            agg["ai_credits"] += (attrs.get("github.copilot.nano_aiu") or 0) / 1e9
            agg["llm_duration_ms"] += _span_ms(span)
        elif op == "execute_tool":
            tool = attrs.get("gen_ai.tool.name") or "unknown"
            t = agg["tools"].setdefault(tool, {"calls": 0, "errors": 0, "duration_ms": 0.0})
            failed = (span.get("status") or {}).get("code") == 2 or "error.type" in attrs
            dur = _span_ms(span)
            t["calls"] += 1
            t["errors"] += int(failed)
            t["duration_ms"] += dur
            agg["tool_calls"] += 1
            agg["tool_errors"] += int(failed)
            agg["tool_duration_ms"] += dur
        elif op == "invoke_agent":
            agg["agent_invocations"] += 1
    for agg in sessions.values():
        agg["ai_credits"] = round(agg["ai_credits"], 3)
        agg["llm_duration_ms"] = round(agg["llm_duration_ms"])
        agg["tool_duration_ms"] = round(agg["tool_duration_ms"])
        agg["total_tokens"] = agg["input_tokens"] + agg["output_tokens"]
        for t in agg["tools"].values():
            t["duration_ms"] = round(t["duration_ms"])
        agg["models"] = [{"model": k, **v} for k, v in agg["models"].items()]
        agg["tools"] = [{"tool": k, **v} for k, v in sorted(agg["tools"].items(), key=lambda kv: -kv[1]["calls"])]
    return sessions


def rehome_subagent_rows(rows: list[dict]) -> dict[str, str]:
    """The CLI logs subagentStart/Stop under a throwaway session id; attach them to the root session.

    Without this the throwaway id looks like a second session for the same story.
    """
    parents = {}
    for row in rows:
        parent = (row.get("raw_payload") or {}).get("parentAgentId") or (row.get("raw_payload") or {}).get("parent_agent_id")
        if row.get("agent_id") and parent and parent != row["agent_id"]:
            parents.setdefault(row["agent_id"], parent)
    for row in rows:
        if row.get("event") not in ("subagentStart", "subagentStop") or not row.get("agent_id"):
            continue
        root, seen = row["agent_id"], set()
        while root in parents and root not in seen:
            seen.add(root)
            root = parents[root]
        if root != row["agent_id"]:
            row["session_id"] = root
    return parents


def descendants_by_root(parents: dict[str, str]) -> dict[str, set[str]]:
    """Every agent id (including ones with no subagentStart, e.g. the story agent) under its root session."""
    result: dict[str, set[str]] = {}
    for agent in parents:
        root, seen = agent, set()
        while root in parents and root not in seen:
            seen.add(root)
            root = parents[root]
        result.setdefault(root, set()).add(agent)
    return result


def build_summary(log_path: Path = LOG_PATH, env_path: Path = ENV_PATH, gh_user=resolve_github_user,
                  verify_prs: bool = False, otel_path: Path | None = None, now_ms: int | None = None) -> dict:
    logs_dir = log_path.parent
    if otel_path:
        otel = load_otel_sessions(otel_path)
    else:
        session_store.sync_otel(logs_dir)
        otel = load_otel_sessions(*session_store.session_files(logs_dir, session_store.OTEL_FILE))
    rows = load_rows(log_path, *session_store.session_files(logs_dir, session_store.HOOKS_FILE))
    subagent_ids = {
        r["agent_id"] for r in rows
        if r.get("event") in ("subagentStart", "subagentStop") and r.get("agent_id")
    }
    descendants = descendants_by_root(rehome_subagent_rows(rows))
    by_session: dict[str, list[dict]] = {}
    for row in rows:
        if row.get("session_id"):
            by_session.setdefault(row["session_id"], []).append(row)

    cached: list = []

    def fallback_user():
        if not cached:
            cached.append(gh_user())
        return cached[0]

    cards = []
    for session_id, events in by_session.items():
        if session_id in subagent_ids:
            continue
        card = summarise_session(session_id, events, by_session, fallback_user, now_ms, descendants.get(session_id, set()))
        if card:
            cards.append(card)
    for card in cards:
        card["otel"] = otel.get(card["session_id"])
        card["log_state"] = session_store.session_state(logs_dir, card["session_id"])
    cards.sort(key=lambda c: c["session_start_ms"], reverse=True)
    story_keys = {key for card in cards for key in card["story_keys"]}
    completed, pr_error = verify_story_prs(story_keys, ENV_PATH.parent) if verify_prs else ([], None)
    for card in cards:
        if set(card["story_keys"]).intersection(completed):
            card["stage"] = "pr"

    flag = read_env_value(TELEMETRY_FLAG, env_path)
    return {
        "enabled": telemetry_enabled(env_path),
        "flag_value": flag,
        "env_path": str(env_path),
        "log_path": str(log_path),
        "log_exists": log_path.exists(),
        "generated_at_ist": to_ist(int(datetime.now(timezone.utc).timestamp() * 1000)),
        "cards": cards,
        "story_count": len(story_keys),
        "completed_story_count": len(completed) if verify_prs and not pr_error else None,
        "completed_story_keys": completed,
        "pr_check_error": pr_error,
    }


def render_text(summary: dict) -> str:
    state = "ENABLED" if summary["enabled"] else "DISABLED"
    out = [f"Telemetry: {state} ({TELEMETRY_FLAG}={summary['flag_value'] or 'unset'} in {summary['env_path']})"]
    if not summary["cards"]:
        out.append("No user-story sessions captured yet.")
    for c in summary["cards"]:
        out += [
            "",
            "-" * 60,
            f"User ID: {c['user_id']}",
            f"User Story: {c['story_key']} - {c['story_prompt']}",
            f"Session overall execution: {c['session_duration_mins']} mins ({c['status']})",
            f"Session Start Time: {c['session_start_ist']}",
            f"Session End Time: {c['session_end_ist']}",
            f"No. of sub-agents: {c['subagent_count']}",
            "Sub-agent execution breakdown:",
        ]
        out += [
            f"  {b['agent_name']} : {b['duration_mins']} mins ({b['runs']} run{'s' if b['runs'] != 1 else ''})"
            for b in c["subagent_breakdown"]
        ] or ["  (none)"]
        out += [f"No. of skills: {c['skill_count']}", "Skill execution breakdown (estimated):"]
        out += [
            f"  {b['skill_name']} : {b['duration_mins']} mins ({b['runs']} run{'s' if b['runs'] != 1 else ''})"
            for b in c["skill_breakdown"]
        ] or ["  (none)"]
        out.append(f"Manual Review Time: {c['manual_review_mins']} mins")
        o = c.get("otel")
        if o:
            out.append(f"Native (OTEL): {o['total_tokens']} tokens, {o['ai_credits']} AI credits, "
                       f"{o['llm_calls']} LLM calls, {o['tool_calls']} tool calls ({o['tool_errors']} failed)")
    return "\n".join(out)


def write_collective(summary: dict, out_path: Path) -> None:
    """One JSON file holding every session's hook metrics merged with its OTEL-native metrics."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps({
        "generated_at_ist": summary["generated_at_ist"],
        "sessions": {c["session_id"]: c for c in summary["cards"]},
    }, indent=2), encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text cards")
    parser.add_argument("--log", type=Path, default=LOG_PATH)
    parser.add_argument("--env", type=Path, default=ENV_PATH)
    parser.add_argument("--verify-prs", action="store_true", help="verify story PRs via gh in configured repositories")
    parser.add_argument("--otel", type=Path, default=None, help=f"OTEL file-exporter output (default: <log dir>/{OTEL_FILE_NAME})")
    parser.add_argument("--out", type=Path, default=None, help="also write the collective per-session JSON here")
    args = parser.parse_args()
    summary = build_summary(args.log, args.env, verify_prs=args.verify_prs, otel_path=args.otel)
    if args.out:
        write_collective(summary, args.out)
    print(json.dumps(summary, indent=2) if args.json else render_text(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
