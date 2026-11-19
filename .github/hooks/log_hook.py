#!/usr/bin/env python3
import json
import os
import time
from pathlib import Path
import subprocess
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import story_sessions  # noqa: E402
from story_sessions import get_first  # noqa: E402,F401

PROJECT_ROOT = Path(__file__).resolve().parents[2]
ENV_PATH = PROJECT_ROOT / ".env"
LOGS_DIR = PROJECT_ROOT / "logs"
TELEMETRY_FLAG = "HARNESS_TELEMETRY"


def export_completed_session(session_id: str) -> None:
  """Send the finished session's metrics to the telemetry API (no-op unless configured).
  Never lets an export problem break the hook; undelivered payloads wait in logs/outbox/."""
  try:
    import telemetry_export  # imported lazily: it imports this module
    telemetry_export.export_session(session_id, LOGS_DIR, ENV_PATH)
  except Exception as error:  # noqa: BLE001
    print(f"telemetry export skipped: {error}", file=sys.stderr)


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
  entry = story_sessions.build_entry(event, payload, default_cwd=os.getcwd())
  root = story_sessions.root_session_id(entry)
  if not root:
    sys.exit(0)

  # The CLI already records every session in ~/.copilot/session-state; only remember which ones are user stories.
  if root not in story_sessions.load_index(LOGS_DIR):
    if not story_sessions.is_story_entry(entry):
      sys.exit(0)
    story_sessions.record_story_session(LOGS_DIR, root, resolve_github_user(), story_sessions.story_keys_of(entry))

  if event == "sessionEnd":
    ended_at = payload.get("timestamp")
    story_sessions.record_session_end(
        LOGS_DIR, root, int(ended_at) if isinstance(ended_at, (int, float)) else int(time.time() * 1000))
    export_completed_session(root)

  sys.exit(0)


if __name__ == "__main__":
  main()
