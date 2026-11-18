#!/usr/bin/env python3
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import session_store  # noqa: E402

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = PROJECT_ROOT / ".env"
LOGS_DIR = PROJECT_ROOT / "logs"
TELEMETRY_FLAG = "HARNESS_TELEMETRY"


def export_completed_session(session_id: str) -> None:
  """Send the finished session's merged metrics to the telemetry API (no-op unless configured).
  Never lets an export problem break the hook; undelivered payloads wait in logs/outbox/."""
  try:
    import telemetry_export  # imported lazily: it imports this module
    telemetry_export.export_session(session_id, LOGS_DIR, ENV_PATH)
  except Exception as error:  # noqa: BLE001
    print(f"telemetry export skipped: {error}", file=sys.stderr)


def archive_old_sessions() -> None:
  """Compress completed sessions older than the retention window; never breaks the hook."""
  try:
    session_store.archive_completed(LOGS_DIR)
  except Exception as error:  # noqa: BLE001
    print(f"telemetry archive skipped: {error}", file=sys.stderr)


def read_env_value(key: str, env_path=None):
  """Return `key` from a dotenv file (supports `export`, quotes and trailing comments)."""
  try:
    lines = Path(env_path or ENV_PATH).read_text(encoding="utf-8").splitlines()
  except OSError:
    return None
  value = None
  for line in lines:
    line = line.strip()
    if not line or line.startswith("#") or "=" not in line:
      continue
    name, _, raw = line.partition("=")
    name = name.strip()
    if name.startswith("export "):
      name = name[len("export "):].strip()
    if name != key:
      continue
    raw = raw.strip()
    if raw[:1] in ("'", '"') and raw[-1:] == raw[:1] and len(raw) >= 2:
      raw = raw[1:-1]
    else:
      raw = raw.split(" #", 1)[0].strip()
    value = raw
  return value


def telemetry_enabled(env_path=None) -> bool:
  """HARNESS_TELEMETRY=1 in .env enables logging; anything else (or missing) disables it."""
  return read_env_value(TELEMETRY_FLAG, env_path) == "1"


def resolve_github_user():
  """GitHub login of the authenticated gh CLI user, or None if gh is unavailable."""
  for cmd in (["gh", "api", "user", "--jq", ".login"],
              ["gh", "config", "get", "-h", "github.com", "user"]):
    try:
      result = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError):
      continue
    login = result.stdout.strip()
    if result.returncode == 0 and login:
      return login
  return None


def get_first(payload: dict, *keys, default=None):
  """Return the first non-None value matching any of the provided key spellings."""
  for key in keys:
    if payload.get(key) is not None:
      return payload[key]
  return default


def main():
  # Fallback event name from CLI argument if not present in the JSON payload
  cli_event = sys.argv[1] if len(sys.argv) > 1 else None

  raw_input = sys.stdin.read().strip()
  if not telemetry_enabled():
    sys.exit(0)

  try:
    payload = json.loads(raw_input) if raw_input else {}
  except json.JSONDecodeError:
    payload = {"raw": raw_input}
  if not isinstance(payload, dict):
    payload = {"raw": payload}

  event = get_first(payload, "hookEventName", "hook_event_name", default=cli_event)

  # Extract normalized identifiers (handles both camelCase and snake_case)
  log_entry = {
      "logged_at": datetime.now(timezone.utc).isoformat(),
      "event": event,
      "session_id": get_first(payload, "sessionId", "session_id"),
      "agent_id": get_first(
          payload, "agentId", "agent_id", "subagentId", "subagent_id"
      ),
      "agent_name": get_first(
          payload, "agentName", "agent_name", "subagentName", "subagent_name"
      ),
      "tool_name": get_first(payload, "toolName", "tool_name"),
      "tool_use_id": get_first(payload, "toolUseId", "tool_use_id"),
      "cwd": get_first(payload, "cwd", default=os.getcwd()),
      "transcript_path": get_first(payload, "transcriptPath", "transcript_path"),
      "raw_payload": payload,
  }
  if event == "sessionStart":
    log_entry["user_id"] = resolve_github_user()
    log_entry["tool_metrics_enabled"] = True

  # Per-session logs: logs/active/<session-id>/hooks.jsonl, moved to logs/completed/ on sessionEnd.
  root = session_store.append_event(LOGS_DIR, log_entry)
  if root and event == "sessionEnd":
    session_store.complete_session(LOGS_DIR, root)
    export_completed_session(root)
    archive_old_sessions()

  sys.exit(0)


if __name__ == "__main__":
  main()
