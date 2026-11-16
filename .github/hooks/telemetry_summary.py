#!/usr/bin/env python3
"""Summarise logs/copilot-hooks.jsonl into one telemetry card per user-story session.

Usage:
  python3 .github/hooks/telemetry_summary.py          # human-readable cards
  python3 .github/hooks/telemetry_summary.py --json   # JSON consumed by onboarding-ui

Metric definitions:
  * Session start      - the session's sessionStart event (else its earliest event).
  * Session end        - the last activity event, excluding idle time before sessionEnd.
  * Overall execution  - session end minus session start.
  * Sub-agents         - subagentStart/subagentStop pairs whose parent is the session.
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
from log_hook import (  # noqa: E402
    ENV_PATH, LOG_PATH, TELEMETRY_FLAG, read_env_value, resolve_github_user, telemetry_enabled,
)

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


def infer_stage(events: list[dict]) -> str:
    stage = "unknown"
    for event in sorted(events, key=lambda row: row["_ms"]):
        if event["event"] not in ("subagentStart", "subagentStop"):
            continue
        payload = event.get("raw_payload") or {}
        name = event.get("agent_name") or payload.get("agentName") or payload.get("agentType") or ""
        inferred = AGENT_STAGES.get(name.lower())
        if inferred:
            stage = inferred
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


def load_rows(log_path: Path) -> list[dict]:
    rows = []
    try:
        lines = log_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return rows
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


def summarise_session(session_id: str, events: list[dict], by_session: dict, fallback_user) -> dict | None:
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

    prompt_history = prompt_history_for(events)
    all_events = events + [r for a in subagent_ids for r in by_session.get(a, [])]
    start_row = next((e for e in events if e["event"] == "sessionStart"), None)
    end_row = next((e for e in reversed(events) if e["event"] == "sessionEnd"), None)
    start_ms = start_row["_ms"] if start_row else min(e["_ms"] for e in all_events)
    end_ms = max(
        (e["_ms"] for e in all_events if e["event"] != "sessionEnd"),
        default=start_ms,
    )

    stops = {e["agent_id"]: e for e in events if e["event"] == "subagentStop" and e.get("agent_id")}
    breakdown: "OrderedDict[str, dict]" = OrderedDict()
    for start in subagent_starts:
        stop = stops.get(start["agent_id"])
        duration = max((stop["_ms"] if stop else end_ms) - start["_ms"], 0)
        name = start.get("agent_name") or (start.get("raw_payload") or {}).get("agentType") or "unknown"
        entry = breakdown.setdefault(name, {"agent_name": name, "runs": 0, "duration_ms": 0})
        entry["runs"] += 1
        entry["duration_ms"] += duration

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
        if (prev["event"] == "agentStop" and nxt["event"] == "userPromptSubmitted"
                and nxt["_ms"] > story_prompt_row["_ms"]):
            review_ms += nxt["_ms"] - prev["_ms"]

    user_id = next((e.get("user_id") for e in events if e.get("user_id")), None)
    return {
        "session_id": session_id,
        "user_id": user_id or fallback_user() or "unknown",
        "story_key": keys[0],
        "story_keys": keys,
        "story_prompt": prompt_of(story_prompt_row).strip(),
        "prompt_count": len(prompt_history),
        "prompt_history": prompt_history,
        "status": "completed" if end_row else "in-progress",
        "stage": infer_stage(all_events),
        "session_start_ist": to_ist(start_ms),
        "session_end_ist": to_ist(end_ms),
        "session_start_ms": start_ms,
        "session_duration_mins": mins(end_ms - start_ms),
        "session_duration_ms": end_ms - start_ms,
        "subagent_count": len(breakdown),
        "subagent_breakdown": [
            {"agent_name": b["agent_name"], "runs": b["runs"],
             "duration_mins": mins(b["duration_ms"]), "duration_ms": b["duration_ms"]}
            for b in breakdown.values()
        ],
        "manual_review_mins": mins(review_ms),
        "manual_review_ms": review_ms,
        "retry_count": retry_count if tool_metrics_available else None,
        "error_count": error_count if tool_metrics_available else None,
    }


def build_summary(log_path: Path = LOG_PATH, env_path: Path = ENV_PATH, gh_user=resolve_github_user,
                  verify_prs: bool = False) -> dict:
    rows = load_rows(log_path)
    subagent_ids = {
        r["agent_id"] for r in rows
        if r.get("event") in ("subagentStart", "subagentStop") and r.get("agent_id")
    }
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
        card = summarise_session(session_id, events, by_session, fallback_user)
        if card:
            cards.append(card)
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
        out.append(f"Manual Review Time: {c['manual_review_mins']} mins")
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--json", action="store_true", help="emit JSON instead of text cards")
    parser.add_argument("--log", type=Path, default=LOG_PATH)
    parser.add_argument("--env", type=Path, default=ENV_PATH)
    parser.add_argument("--verify-prs", action="store_true", help="verify story PRs via gh in configured repositories")
    args = parser.parse_args()
    summary = build_summary(args.log, args.env, verify_prs=args.verify_prs)
    print(json.dumps(summary, indent=2) if args.json else render_text(summary))
    return 0


if __name__ == "__main__":
    sys.exit(main())
