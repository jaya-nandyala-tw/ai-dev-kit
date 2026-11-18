"""Postgres persistence for completed sessions."""
from __future__ import annotations

from pathlib import Path

from psycopg_pool import ConnectionPool

from .models import SessionIn

SCHEMA_PATH = Path(__file__).with_name("schema.sql")

UPSERT_SESSION = """
INSERT INTO session_metrics (
    session_id, user_ref, story_keys, story_title, final_stage, started_at, ended_at,
    overall_ms, manual_review_ms, prompt_count, subagent_count, skill_count, retry_count, error_count,
    has_otel, input_tokens, output_tokens, cache_read_tokens, cache_write_tokens, total_tokens,
    ai_credits, llm_calls, llm_duration_ms, tool_calls, tool_errors, tool_duration_ms
) VALUES (
    %(session_id)s, %(user_ref)s, %(story_keys)s, %(story_title)s, %(final_stage)s, %(started_at)s, %(ended_at)s,
    %(overall_ms)s, %(manual_review_ms)s, %(prompt_count)s, %(subagent_count)s, %(skill_count)s, %(retry_count)s, %(error_count)s,
    %(has_otel)s, %(input_tokens)s, %(output_tokens)s, %(cache_read_tokens)s, %(cache_write_tokens)s, %(total_tokens)s,
    %(ai_credits)s, %(llm_calls)s, %(llm_duration_ms)s, %(tool_calls)s, %(tool_errors)s, %(tool_duration_ms)s
)
ON CONFLICT (session_id) DO UPDATE SET
    user_ref = EXCLUDED.user_ref, story_keys = EXCLUDED.story_keys, story_title = EXCLUDED.story_title,
    final_stage = EXCLUDED.final_stage, started_at = EXCLUDED.started_at, ended_at = EXCLUDED.ended_at,
    overall_ms = EXCLUDED.overall_ms, manual_review_ms = EXCLUDED.manual_review_ms,
    prompt_count = EXCLUDED.prompt_count, subagent_count = EXCLUDED.subagent_count,
    skill_count = EXCLUDED.skill_count, retry_count = EXCLUDED.retry_count, error_count = EXCLUDED.error_count,
    has_otel = EXCLUDED.has_otel, input_tokens = EXCLUDED.input_tokens, output_tokens = EXCLUDED.output_tokens,
    cache_read_tokens = EXCLUDED.cache_read_tokens, cache_write_tokens = EXCLUDED.cache_write_tokens,
    total_tokens = EXCLUDED.total_tokens, ai_credits = EXCLUDED.ai_credits, llm_calls = EXCLUDED.llm_calls,
    llm_duration_ms = EXCLUDED.llm_duration_ms, tool_calls = EXCLUDED.tool_calls,
    tool_errors = EXCLUDED.tool_errors, tool_duration_ms = EXCLUDED.tool_duration_ms, updated_at = now()
"""

OTEL_COLUMNS = (
    "input_tokens", "output_tokens", "cache_read_tokens", "cache_write_tokens", "total_tokens",
    "ai_credits", "llm_calls", "llm_duration_ms", "tool_calls", "tool_errors", "tool_duration_ms",
)


def session_row(session: SessionIn) -> dict:
    row = {
        "session_id": session.session_id,
        "user_ref": session.user_ref,
        "story_keys": session.story_keys,
        "story_title": session.story_title,
        "final_stage": session.final_stage,
        "started_at": session.started_at,
        "ended_at": session.ended_at,
        "overall_ms": session.overall_ms,
        "manual_review_ms": session.manual_review_ms,
        "prompt_count": session.prompt_count,
        "subagent_count": len(session.subagents),
        "skill_count": len(session.skills),
        "retry_count": session.retry_count,
        "error_count": session.error_count,
        "has_otel": session.otel is not None,
    }
    otel = session.otel.model_dump() if session.otel else {}
    row.update({column: otel.get(column) for column in OTEL_COLUMNS})
    return row


def _merge(items, key):
    """Collapse duplicate names so the child-table primary keys can't collide."""
    merged: dict = {}
    for item in items:
        name = key(item)
        if name in merged:
            merged[name] = tuple(a + b for a, b in zip(merged[name], item[1:]))
        else:
            merged[name] = tuple(item[1:])
    return [(name, *values) for name, values in merged.items()]


class PgStore:
    def __init__(self, database_url: str):
        self.pool = ConnectionPool(database_url, min_size=1, max_size=5, open=False)

    def open(self) -> None:
        self.pool.open(wait=True, timeout=30)
        with self.pool.connection() as conn:
            conn.execute(SCHEMA_PATH.read_text(encoding="utf-8"))

    def close(self) -> None:
        self.pool.close()

    def ping(self) -> bool:
        with self.pool.connection() as conn:
            return conn.execute("SELECT 1").fetchone() == (1,)

    def save(self, session: SessionIn) -> None:
        """Upsert one session, replacing its child rows so a resumed-and-completed-again session stays exact."""
        sid = session.session_id
        agents = _merge([(b.name, b.runs, b.duration_ms) for b in session.subagents], lambda r: r[0])
        skills = _merge([(b.name, b.runs, b.duration_ms) for b in session.skills], lambda r: r[0])
        models = _merge([(m.model, m.calls, m.input_tokens, m.output_tokens) for m in session.models], lambda r: r[0])
        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(UPSERT_SESSION, session_row(session))
                for table in ("session_subagents", "session_skills", "session_models"):
                    conn.execute(f"DELETE FROM {table} WHERE session_id = %s", (sid,))
                with conn.cursor() as cur:
                    cur.executemany(
                        "INSERT INTO session_subagents (session_id, agent_name, runs, duration_ms) VALUES (%s, %s, %s, %s)",
                        [(sid, *row) for row in agents],
                    )
                    cur.executemany(
                        "INSERT INTO session_skills (session_id, skill_name, runs, duration_ms) VALUES (%s, %s, %s, %s)",
                        [(sid, *row) for row in skills],
                    )
                    cur.executemany(
                        "INSERT INTO session_models (session_id, model, calls, input_tokens, output_tokens) VALUES (%s, %s, %s, %s, %s)",
                        [(sid, *row) for row in models],
                    )
