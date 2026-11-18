#!/usr/bin/env python3
"""Export completed-session metrics to the telemetry API (FastAPI -> Postgres -> Grafana).

Called by log_hook.py on `sessionEnd`, after the session folder has moved to logs/completed/.
The merged card (hook metrics + native OTEL metrics) is built by telemetry_summary.py, reduced to a
whitelist of fields, and POSTed to `<TELEMETRY_API_URL>/v1/sessions`.

PII: the GitHub user id is never sent. It is replaced by a salted HMAC pseudonym (`u_<12 hex>`), and
the free-text story title is scrubbed of the user id and e-mail addresses.

Config (repo-root .env, all optional; export is skipped unless URL and key are set):
  TELEMETRY_API_URL     e.g. http://localhost:8000
  TELEMETRY_API_KEY     shared secret sent as X-API-Key
  TELEMETRY_USER_SALT   team-wide secret salt so the same user gets the same pseudonym on every machine;
                        without it every user is reported as `u_anonymous`

A payload that cannot be delivered is kept in logs/outbox/<session-id>.json and retried on the next export.

  python3 .github/hooks/telemetry_export.py export <session-id>   # export one completed session
  python3 .github/hooks/telemetry_export.py flush                 # retry the outbox only
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import telemetry_summary  # noqa: E402
from log_hook import ENV_PATH, LOGS_DIR, read_env_value  # noqa: E402

OUTBOX_DIR = "outbox"
REJECTED_SUFFIX = ".rejected"
POST_TIMEOUT_SECONDS = 5
TITLE_MAX_CHARS = 200
EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def mask_user(user_id: str | None, salt: str | None) -> str:
    """Stable, non-reversible pseudonym for a user id; the raw id is never stored or sent."""
    if not user_id:
        return "u_unknown"
    if not salt:
        return "u_anonymous"
    digest = hmac.new(salt.encode("utf-8"), user_id.strip().lower().encode("utf-8"), hashlib.sha256).hexdigest()
    return f"u_{digest[:12]}"


def scrub_text(text: str | None, user_id: str | None) -> str:
    text = EMAIL_RE.sub("[redacted]", text or "")
    if user_id:
        text = re.sub(re.escape(user_id), "[redacted]", text, flags=re.IGNORECASE)
    return " ".join(text.split())[:TITLE_MAX_CHARS]


def _iso(ms: int | float | None) -> str | None:
    if ms is None:
        return None
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat()


def build_payload(card: dict, salt: str | None) -> dict:
    """Whitelist of fields sent to the API. Never includes user_id, prompts or prompt history."""
    otel = card.get("otel")
    start_ms = card.get("session_start_ms")
    end_ms = card.get("session_end_ms") or start_ms
    payload = {
        "session_id": card["session_id"],
        "user_ref": mask_user(card.get("user_id"), salt),
        "story_keys": card.get("story_keys") or [card["story_key"]],
        "story_title": scrub_text(card.get("story_prompt"), card.get("user_id")),
        "final_stage": card.get("stage") or "unknown",
        "started_at": _iso(start_ms),
        "ended_at": _iso(end_ms),
        "overall_ms": card.get("session_duration_ms", 0),
        "manual_review_ms": card.get("manual_review_ms", 0),
        "prompt_count": card.get("prompt_count", 0),
        "retry_count": card.get("retry_count"),
        "error_count": card.get("error_count"),
        "subagents": [
            {"name": b["agent_name"], "runs": b["runs"], "duration_ms": b["duration_ms"]}
            for b in card.get("subagent_breakdown", [])
        ],
        "skills": [
            {"name": b["skill_name"], "runs": b["runs"], "duration_ms": b["duration_ms"]}
            for b in card.get("skill_breakdown", [])
        ],
        "otel": None,
        "models": [],
    }
    if otel:
        payload["otel"] = {
            key: otel[key] for key in (
                "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "total_tokens",
                "ai_credits", "llm_calls", "llm_duration_ms", "tool_calls", "tool_errors", "tool_duration_ms",
            )
        }
        payload["models"] = [
            {"model": m["model"], "calls": m["calls"], "input_tokens": m["input_tokens"],
             "output_tokens": m["output_tokens"]}
            for m in otel.get("models", [])
        ]
    return payload


def load_config(env_path: Path = ENV_PATH) -> dict:
    return {
        "url": (read_env_value("TELEMETRY_API_URL", env_path) or "").strip().rstrip("/"),
        "key": (read_env_value("TELEMETRY_API_KEY", env_path) or "").strip(),
        "salt": (read_env_value("TELEMETRY_USER_SALT", env_path) or "").strip(),
    }


def post_payload(url: str, api_key: str, payload: dict, timeout: float = POST_TIMEOUT_SECONDS) -> str:
    """Returns `sent`, `retry` (network/server problem) or `rejected` (the API refused the payload)."""
    request = urllib.request.Request(
        f"{url}/v1/sessions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "X-API-Key": api_key},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout):
            return "sent"
    except urllib.error.HTTPError as error:
        retryable = error.code in (401, 403, 408, 429) or error.code >= 500
        return "retry" if retryable else "rejected"
    except (urllib.error.URLError, OSError, ValueError):
        return "retry"


def _outbox(logs_dir: Path) -> Path:
    path = logs_dir / OUTBOX_DIR
    path.mkdir(parents=True, exist_ok=True)
    return path


def flush_outbox(logs_dir: Path = LOGS_DIR, env_path: Path = ENV_PATH) -> dict:
    config = load_config(env_path)
    result = {"sent": 0, "retry": 0, "rejected": 0}
    if not (config["url"] and config["key"]) or not (logs_dir / OUTBOX_DIR).is_dir():
        return result
    for path in sorted((logs_dir / OUTBOX_DIR).glob("*.json")):
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            path.rename(path.with_suffix(path.suffix + REJECTED_SUFFIX))
            result["rejected"] += 1
            continue
        outcome = post_payload(config["url"], config["key"], payload)
        result[outcome] += 1
        if outcome == "sent":
            path.unlink(missing_ok=True)
        elif outcome == "rejected":
            path.rename(path.with_suffix(path.suffix + REJECTED_SUFFIX))
    return result


def _completed_cards(logs_dir: Path, env_path: Path, only_session: str | None = None) -> list[dict]:
    cards = telemetry_summary.build_summary(logs_dir, env_path, only_session=only_session)["cards"]
    return [card for card in cards if card.get("log_state") == "completed" and card.get("status") == "completed"]


def export_sessions(session_ids: list[str] | None, logs_dir: Path = LOGS_DIR, env_path: Path = ENV_PATH) -> dict:
    """Queue the given completed sessions (all of them when None) and deliver the outbox."""
    config = load_config(env_path)
    if not (config["url"] and config["key"]):
        return {"status": "disabled", "queued": 0}
    queued = 0
    only = session_ids[0] if session_ids and len(session_ids) == 1 else None
    for card in _completed_cards(logs_dir, env_path, only):
        if session_ids is not None and card["session_id"] not in session_ids:
            continue
        payload = build_payload(card, config["salt"])
        (_outbox(logs_dir) / f"{card['session_id']}.json").write_text(json.dumps(payload), encoding="utf-8")
        queued += 1
    return {"status": "ok", "queued": queued, **flush_outbox(logs_dir, env_path)}


def export_session(session_id: str, logs_dir: Path = LOGS_DIR, env_path: Path = ENV_PATH) -> dict:
    return export_sessions([session_id], logs_dir, env_path)


def main(argv: list[str]) -> int:
    command = argv[1] if len(argv) > 1 else ""
    if command == "export" and len(argv) == 3:
        result = export_session(argv[2])
    elif command == "flush":
        result = flush_outbox()
    else:
        print("usage: telemetry_export.py export <session-id> | flush")
        return 2
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
