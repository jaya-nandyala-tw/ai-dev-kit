"""Story-session index and reader for the Copilot CLI's own session-state.

The CLI already records every session under ~/.copilot/session-state/<session-id>/events.jsonl, including
each hook invocation (`hook.start`), tool calls, sub-agents and per-call token usage. Nothing is copied into
logs/. The only thing this repo stores is an index of which sessions are user-story sessions:

  logs/story-sessions.jsonl   one JSON line per update: {session_id, user_id, story_keys, first_seen, ended_at_ms}

A session is a story session when a prompt mentions `@story` or a JIRA-style key (PROJ-123), or the `story`
agent runs. The hook adds the session to the index; telemetry_summary.py reads only the indexed sessions'
events.jsonl and rebuilds the same hook-event rows and native usage metrics the cards are computed from.
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

INDEX_FILE = "story-sessions.jsonl"
EVENTS_FILE = "events.jsonl"

STORY_KEY_RE = re.compile(r"\b([A-Za-z]{2,10}[0-9]*-\d+)\b")
STORY_AGENT_RE = re.compile(r"(?<![\w@])@story\b", re.IGNORECASE)
# Hyphenated tokens that look like ticket keys but aren't.
NON_STORY_PREFIXES = frozenset({
    "UTF", "SHA", "GPT", "ISO", "PEP", "RFC", "TLS", "SSL", "HTTP", "MD", "ES", "PY", "PYTHON",
    "NODE", "CLAUDE", "SONNET", "OPUS", "HAIKU", "LLAMA", "STEP", "TASK", "PHASE", "OPTION",
})
# Event types the reader parses; every other line (system prompts, model snapshots...) is skipped unparsed.
WANTED_TYPES = (
    "hook.start", "session.usage_record", "session.usage_checkpoint", "session.shutdown",
    "tool.execution_start", "tool.execution_complete", "subagent.started",
)
END_TOLERANCE_MS = 60_000


def session_state_dir() -> Path:
  return Path(os.environ.get("COPILOT_HOME") or Path.home() / ".copilot") / "session-state"


def story_keys_in(text: str) -> list[str]:
  keys = []
  for match in STORY_KEY_RE.finditer(text or ""):
    key = match.group(1).upper()
    if key.split("-", 1)[0] not in NON_STORY_PREFIXES and key not in keys:
      keys.append(key)
  return keys


def is_story_text(text: str) -> bool:
  return bool(STORY_AGENT_RE.search(text or "")) or bool(story_keys_in(text))


def get_first(payload: dict, *keys, default=None):
  """Return the first non-None value matching any of the provided key spellings."""
  for key in keys:
    if payload.get(key) is not None:
      return payload[key]
  return default


def build_entry(event, payload: dict, logged_at: str | None = None, default_cwd: str | None = None) -> dict:
  """Normalise a hook payload (camelCase or snake_case) into the row shape the summary works on."""
  return {
      "logged_at": logged_at or datetime.now(timezone.utc).isoformat(),
      "event": event,
      "session_id": get_first(payload, "sessionId", "session_id"),
      "agent_id": get_first(payload, "agentId", "agent_id", "subagentId", "subagent_id"),
      "agent_name": get_first(payload, "agentName", "agent_name", "subagentName", "subagent_name"),
      "tool_name": get_first(payload, "toolName", "tool_name"),
      "tool_use_id": get_first(payload, "toolUseId", "tool_use_id"),
      "cwd": get_first(payload, "cwd", default=default_cwd),
      "transcript_path": get_first(payload, "transcriptPath", "transcript_path"),
      "raw_payload": payload,
  }


def root_session_id(entry: dict) -> str | None:
  """The session whose session-state folder holds this event: the transcript's folder when the payload names
  it, else the parent agent, else the event's own session."""
  transcript = entry.get("transcript_path")
  if transcript and Path(str(transcript)).name == EVENTS_FILE:
    return Path(str(transcript)).parent.name
  payload = entry.get("raw_payload") or {}
  return payload.get("parentAgentId") or payload.get("parent_agent_id") or entry.get("session_id") or entry.get("agent_id")


def is_story_entry(entry: dict) -> bool:
  """True when the event shows a user-story session: the @story agent runs, or a prompt names it or a ticket key."""
  payload = entry.get("raw_payload") if isinstance(entry.get("raw_payload"), dict) else {}
  agent = str(entry.get("agent_name") or payload.get("agentType") or "").lower()
  if agent == "story":
    return True
  return any(is_story_text(str(payload.get(key) or "")) for key in ("prompt", "initialPrompt"))


def story_keys_of(entry: dict) -> list[str]:
  payload = entry.get("raw_payload") if isinstance(entry.get("raw_payload"), dict) else {}
  return story_keys_in(" ".join(str(payload.get(key) or "") for key in ("prompt", "initialPrompt")))


# ---- index -----------------------------------------------------------------------------------------------

def index_path(logs: Path) -> Path:
  return logs / INDEX_FILE


def load_index(logs: Path) -> dict[str, dict]:
  """Indexed story sessions, oldest first. Later lines for the same session update earlier ones."""
  sessions: dict[str, dict] = {}
  try:
    lines = index_path(logs).read_text(encoding="utf-8").splitlines()
  except OSError:
    return sessions
  for line in lines:
    try:
      item = json.loads(line)
    except json.JSONDecodeError:
      continue
    if not isinstance(item, dict) or not item.get("session_id"):
      continue
    merged = sessions.setdefault(item["session_id"], {})
    merged.update({key: value for key, value in item.items() if value not in (None, [])})
  return sessions


def _append_index(logs: Path, item: dict) -> None:
  logs.mkdir(parents=True, exist_ok=True)
  with index_path(logs).open("a", encoding="utf-8") as handle:
    handle.write(json.dumps(item) + "\n")


def record_story_session(logs: Path, session_id: str, user_id: str | None, story_keys: list[str]) -> None:
  _append_index(logs, {
      "session_id": session_id,
      "user_id": user_id,
      "story_keys": story_keys,
      "first_seen": datetime.now(timezone.utc).isoformat(),
  })


def record_session_end(logs: Path, session_id: str, ended_at_ms: int) -> None:
  """The CLI writes sessionEnd to events.jsonl asynchronously; remember it here so a just-ended session is
  already seen as completed (and exportable)."""
  _append_index(logs, {"session_id": session_id, "ended_at_ms": ended_at_ms})


# ---- reading session-state -------------------------------------------------------------------------------

def _read_events(path: Path) -> list[dict]:
  events = []
  try:
    handle = path.open(encoding="utf-8", errors="replace")
  except OSError:
    return events
  with handle:
    for line in handle:
      head = line[:80]
      if not any(kind in head for kind in WANTED_TYPES):
        continue
      try:
        event = json.loads(line)
      except json.JSONDecodeError:
        continue
      if isinstance(event, dict):
        events.append(event)
  return events


def _ms(timestamp) -> int | None:
  if isinstance(timestamp, str):
    try:
      return int(datetime.fromisoformat(timestamp.replace("Z", "+00:00")).timestamp() * 1000)
    except ValueError:
      return None
  return None


def hook_rows(events: list[dict], session_id: str, user_id: str | None = None,
              ended_at_ms: int | None = None) -> list[dict]:
  """Rebuild the hook-event rows (exactly what log_hook.py used to write) from the `hook.start` events."""
  rows = []
  shutdown_ms = None
  for event in events:
    data = event.get("data") or {}
    if event.get("type") == "session.shutdown":
      shutdown_ms = _ms(event.get("timestamp"))
    if event.get("type") != "hook.start":
      continue
    payload = data.get("input")
    if isinstance(payload, str):
      try:
        payload = json.loads(payload)
      except json.JSONDecodeError:
        continue
    if not isinstance(payload, dict) or not data.get("hookType"):
      continue
    logged_at = event.get("timestamp")
    calls = payload.get("toolCalls")
    if data["hookType"] == "preToolUse" and isinstance(calls, list):
      # The CLI batches parallel tool calls into one preToolUse; the summary works per call.
      base = {key: payload[key] for key in ("sessionId", "cwd") if key in payload}
      for call in calls:
        if isinstance(call, dict):
          rows.append(build_entry("preToolUse", {**base, "toolCallId": call.get("id"), "toolName": call.get("name"),
                                                 "toolArgs": call.get("args")}, logged_at=logged_at))
      continue
    rows.append(build_entry(data["hookType"], payload, logged_at=logged_at))
  if user_id:
    target = next((r for r in rows if r["event"] == "sessionStart"), rows[0] if rows else None)
    if target:
      target["user_id"] = user_id
  end_ms = ended_at_ms or shutdown_ms
  if end_ms and rows and not any(r["event"] == "sessionEnd" for r in rows):
    last_ms = max((_ms(r["logged_at"]) or 0) for r in rows)
    if end_ms >= last_ms - END_TOLERANCE_MS:  # later activity means the session was resumed
      rows.append(build_entry("sessionEnd", {"sessionId": session_id, "timestamp": end_ms, "reason": "shutdown"},
                              logged_at=datetime.fromtimestamp(end_ms / 1000, tz=timezone.utc).isoformat()))
  return rows


def usage_metrics(events: list[dict]) -> dict | None:
  """Tokens, AI credits, models, LLM calls and tool calls/failures/latency of the whole session (all agents)."""
  agg = {
      "input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0, "cache_write_tokens": 0,
      "ai_credits": 0.0, "llm_calls": 0, "llm_duration_ms": 0, "tool_calls": 0, "tool_errors": 0,
      "tool_duration_ms": 0, "agent_invocations": 0, "models": {}, "tools": {},
  }
  nano_aiu = 0.0
  started: dict[str, tuple[str, int]] = {}
  for event in events:
    kind, data = event.get("type"), event.get("data") or {}
    if kind == "session.usage_record":
      usage = data.get("usage")
      if isinstance(usage, str):
        try:
          usage = json.loads(usage)
        except json.JSONDecodeError:
          continue
      if not isinstance(usage, dict):
        continue
      model = usage.get("model") or "unknown"
      entry = agg["models"].setdefault(model, {"calls": 0, "input_tokens": 0, "output_tokens": 0})
      tokens_in, tokens_out = usage.get("inputTokens") or 0, usage.get("outputTokens") or 0
      entry["calls"] += 1
      entry["input_tokens"] += tokens_in
      entry["output_tokens"] += tokens_out
      agg["llm_calls"] += 1
      agg["input_tokens"] += tokens_in
      agg["output_tokens"] += tokens_out
      agg["cache_read_tokens"] += usage.get("cacheReadTokens") or 0
      agg["cache_write_tokens"] += usage.get("cacheWriteTokens") or 0
      agg["llm_duration_ms"] += usage.get("duration") or 0
    elif kind in ("session.usage_checkpoint", "session.shutdown"):
      nano_aiu = max(nano_aiu, float(data.get("totalNanoAiu") or 0))
    elif kind == "subagent.started":
      agg["agent_invocations"] += 1
    elif kind == "tool.execution_start" and data.get("toolCallId"):
      started[data["toolCallId"]] = (data.get("toolName") or "unknown", _ms(event.get("timestamp")) or 0)
    elif kind == "tool.execution_complete" and data.get("toolCallId") in started:
      tool, start_ms = started.pop(data["toolCallId"])
      duration = max(0, (_ms(event.get("timestamp")) or start_ms) - start_ms)
      failed = data.get("success") is False
      entry = agg["tools"].setdefault(tool, {"calls": 0, "errors": 0, "duration_ms": 0})
      entry["calls"] += 1
      entry["errors"] += int(failed)
      entry["duration_ms"] += duration
      agg["tool_calls"] += 1
      agg["tool_errors"] += int(failed)
      agg["tool_duration_ms"] += duration
  if not agg["llm_calls"] and not agg["tool_calls"]:
    return None
  agg["ai_credits"] = round(nano_aiu / 1e9, 3)
  agg["total_tokens"] = agg["input_tokens"] + agg["output_tokens"]
  agg["models"] = [{"model": k, **v} for k, v in agg["models"].items()]
  agg["tools"] = [{"tool": k, **v} for k, v in sorted(agg["tools"].items(), key=lambda kv: -kv[1]["calls"])]
  return agg


def load_session(session_id: str, state_dir: Path, user_id: str | None = None,
                 ended_at_ms: int | None = None) -> tuple[list[dict], dict | None] | None:
  """(hook rows, native usage metrics) for a session, or None when the CLI no longer has its events."""
  path = state_dir / session_id / EVENTS_FILE
  if not path.is_file():
    return None
  events = _read_events(path)
  return hook_rows(events, session_id, user_id, ended_at_ms), usage_metrics(events)


# ---- backfill --------------------------------------------------------------------------------------------

def _session_git_root(folder: Path) -> str:
  try:
    for line in (folder / "workspace.yaml").read_text(encoding="utf-8").splitlines():
      if line.startswith("git_root:"):
        return line.partition(":")[2].strip().strip("'\"")
  except OSError:
    pass
  return ""


def backfill(logs: Path, state_dir: Path, repo_root: Path) -> list[str]:
  """Index existing story sessions of this repo that predate the index (the hook only sees new ones)."""
  known = load_index(logs)
  added = []
  for folder in sorted(state_dir.iterdir()) if state_dir.is_dir() else []:
    git_root = _session_git_root(folder)
    if folder.name in known or not git_root or Path(git_root).resolve() != repo_root.resolve():
      continue
    for event in _read_events(folder / EVENTS_FILE):
      data = event.get("data") or {}
      if event.get("type") != "hook.start" or data.get("hookType") not in ("sessionStart", "userPromptSubmitted"):
        continue
      payload = data.get("input")
      payload = payload if isinstance(payload, dict) else {}
      entry = build_entry(data["hookType"], payload)
      if is_story_entry(entry):
        record_story_session(logs, folder.name, None, story_keys_of(entry))
        added.append(folder.name)
        break
  return added


if __name__ == "__main__":
  root = Path(__file__).resolve().parents[2]
  if len(sys.argv) > 1 and sys.argv[1] == "backfill":
    print(json.dumps({"indexed": backfill(root / "logs", session_state_dir(), root)}))
  else:
    print("usage: story_sessions.py backfill")
    sys.exit(2)
