-- Completed-session metrics. Only masked user pseudonyms are stored; raw user ids never reach this DB.
-- Applied idempotently by the API at startup.

CREATE TABLE IF NOT EXISTS session_metrics (
    session_id        text PRIMARY KEY,
    user_ref          text NOT NULL CHECK (user_ref ~ '^u_([0-9a-f]{12}|anonymous|unknown)$'),
    story_keys        text[] NOT NULL,
    story_title       text NOT NULL DEFAULT '',
    final_stage       text NOT NULL,
    started_at        timestamptz NOT NULL,
    ended_at          timestamptz NOT NULL,
    overall_ms        bigint NOT NULL CHECK (overall_ms >= 0),
    manual_review_ms  bigint NOT NULL DEFAULT 0 CHECK (manual_review_ms >= 0),
    prompt_count      integer NOT NULL DEFAULT 0,
    subagent_count    integer NOT NULL DEFAULT 0,
    skill_count       integer NOT NULL DEFAULT 0,
    retry_count       integer,
    error_count       integer,
    has_otel          boolean NOT NULL DEFAULT false,
    input_tokens      bigint,
    output_tokens     bigint,
    cache_read_tokens bigint,
    cache_write_tokens bigint,
    total_tokens      bigint,
    ai_credits        numeric(14, 3),
    llm_calls         integer,
    llm_duration_ms   bigint,
    tool_calls        integer,
    tool_errors       integer,
    tool_duration_ms  bigint,
    ingested_at       timestamptz NOT NULL DEFAULT now(),
    updated_at        timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS session_metrics_started_at_idx ON session_metrics (started_at);
CREATE INDEX IF NOT EXISTS session_metrics_user_ref_idx ON session_metrics (user_ref);
CREATE INDEX IF NOT EXISTS session_metrics_story_keys_idx ON session_metrics USING gin (story_keys);

CREATE TABLE IF NOT EXISTS session_subagents (
    session_id  text NOT NULL REFERENCES session_metrics (session_id) ON DELETE CASCADE,
    agent_name  text NOT NULL,
    runs        integer NOT NULL,
    duration_ms bigint NOT NULL,
    PRIMARY KEY (session_id, agent_name)
);

CREATE TABLE IF NOT EXISTS session_skills (
    session_id  text NOT NULL REFERENCES session_metrics (session_id) ON DELETE CASCADE,
    skill_name  text NOT NULL,
    runs        integer NOT NULL,
    duration_ms bigint NOT NULL,
    PRIMARY KEY (session_id, skill_name)
);

CREATE TABLE IF NOT EXISTS session_models (
    session_id    text NOT NULL REFERENCES session_metrics (session_id) ON DELETE CASCADE,
    model         text NOT NULL,
    calls         integer NOT NULL,
    input_tokens  bigint NOT NULL,
    output_tokens bigint NOT NULL,
    PRIMARY KEY (session_id, model)
);
