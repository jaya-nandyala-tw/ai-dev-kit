"use client";

import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { fetchTelemetry } from "@/lib/apiClient";
import type { TelemetryCard, TelemetryOtel, TelemetryStage, TelemetrySummary } from "@/types";

const REFRESH_MS = 30_000;
const PAGE_SIZES = [2, 3, 5, 10];
const DEFAULT_PAGE_SIZE = 2;

function formatSessionDate(value: string): string {
  return value.replace(/^(\d{4})-(\d{2})-(\d{2})/, (_, year: string, month: string, day: string) =>
    `${day}/${month}/${year.slice(-2)}`,
  );
}
const STAGE_LABELS: Record<TelemetryStage, string> = {
  intake: "Intake",
  planning: "Planning",
  implementation: "Implementation",
  review: "Review",
  pr: "PR created",
  unknown: "Unknown",
};
// The sub-agents the story agent is expected to call, in order; the breakdown always shows these.
const EXECUTION_STAGES = [
  { label: "Intake", agents: ["intake"] },
  { label: "Implementation", agents: ["implement"] },
  { label: "Verify", agents: ["verify"] },
  { label: "Git", agents: ["git"] },
];

// Skills run inside the calling agent's session, so their time is an estimate.
const EXPECTED_SKILLS = ["plan-story", "code-review"];

function formatDuration(milliseconds: number): string {
  const totalSeconds = Math.max(0, Math.floor(milliseconds / 1000));
  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.floor((totalSeconds % 3600) / 60);
  const seconds = totalSeconds % 60;
  if (hours) return `${hours}h ${minutes}m${seconds ? ` ${seconds}s` : ""}`;
  if (minutes) return `${minutes}m${seconds ? ` ${seconds}s` : ""}`;
  return `${seconds}s`;
}

// Not a wizard step — like /context, telemetry is ongoing, so it lives as its own page. Cards are
// re-derived from logs/active and logs/completed on every poll, so new story sessions appear automatically.
export default function TelemetryPage() {
  const [summary, setSummary] = useState<TelemetrySummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [storyFilter, setStoryFilter] = useState("");
  const [userFilter, setUserFilter] = useState("");
  const [stageFilter, setStageFilter] = useState("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE);

  useEffect(() => {
    let cancelled = false;
    let refreshing = false;
    function refresh() {
      if (refreshing) return;
      refreshing = true;
      fetchTelemetry()
        .then((res) => {
          if (cancelled) return;
          if (res.error) {
            setError(res.error);
          } else {
            setSummary(res);
            setError(null);
          }
        })
        .catch((err: unknown) => !cancelled && setError(String(err)))
        .finally(() => { refreshing = false; });
    }
    refresh();
    const timer = setInterval(refresh, REFRESH_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, []);

  const storyKeys = Array.from(new Set(summary?.cards.flatMap((card) => card.story_keys) ?? [])).sort();
  const userIds = Array.from(new Set(summary?.cards.map((card) => card.user_id) ?? [])).sort();
  const filteredCards = summary?.cards.filter((card) =>
    (!storyFilter || card.story_keys.includes(storyFilter)) &&
    (!userFilter || card.user_id === userFilter) &&
    (!stageFilter || card.stage === stageFilter),
  ) ?? [];
  const pageCount = Math.max(1, Math.ceil(filteredCards.length / pageSize));
  const currentPage = Math.min(page, pageCount);
  const pagedCards = filteredCards.slice((currentPage - 1) * pageSize, currentPage * pageSize);
  const pagination = (
    <Pagination
      page={currentPage}
      pageCount={pageCount}
      pageSize={pageSize}
      total={filteredCards.length}
      onPage={setPage}
      onPageSize={(size) => { setPageSize(size); setPage(1); }}
    />
  );

  return (
    <div className="max-w-7xl mx-auto space-y-8 anim-fade-in-up">
      <div>
        <p className="label-micro mb-2">Telemetry</p>
        <h1 className="text-2xl sm:text-3xl font-bold tracking-tight mb-3 max-w-2xl">User story sessions.</h1>
        <p className="text-base text-[var(--muted)] max-w-2xl">
          One card per agent session that worked on a user story, computed from{" "}
          <code className="mono text-xs">logs/active</code> and <code className="mono text-xs">logs/completed</code>. Refreshes every {REFRESH_MS / 1000}s.
        </p>
      </div>

      {summary && <FlagBanner summary={summary} />}
      <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1fr)_18rem]">
      <aside className="lg:col-start-2 lg:row-start-1 lg:sticky lg:top-20">
      {summary && (
        <section className="panel-flat p-5 space-y-4" aria-label="Overall telemetry summary">
          <h2 className="text-lg font-bold">Overall summary</h2>
          <div className="space-y-5">
            <dl className="grid grid-cols-2 gap-4 lg:grid-cols-1">
              <Metric label="No. of stories" value={String(summary.story_count)} />
              <Metric label="Completed (PR created)" value={summary.completed_story_count === null ? "Unavailable" : String(summary.completed_story_count)} />
            </dl>
            <label className="block text-sm space-y-1">
              <span className="block text-[var(--muted)]">Filter by user ID</span>
              <select className="field-input w-full" value={userFilter} onChange={(event) => { setUserFilter(event.target.value); setPage(1); }}>
                <option value="">All users</option>
                {userIds.map((userId) => <option key={userId} value={userId}>{userId}</option>)}
              </select>
            </label>
            <label className="block text-sm space-y-1">
              <span className="block text-[var(--muted)]">Filter by user story</span>
              <select className="field-input w-full" value={storyFilter} onChange={(event) => { setStoryFilter(event.target.value); setPage(1); }}>
                <option value="">All stories</option>
                {storyKeys.map((key) => <option key={key} value={key}>{key}</option>)}
              </select>
            </label>
            <label className="block text-sm space-y-1">
              <span className="block text-[var(--muted)]">Filter by story stage</span>
              <select className="field-input w-full" value={stageFilter} onChange={(event) => { setStageFilter(event.target.value); setPage(1); }}>
                <option value="">All stages</option>
                {Object.entries(STAGE_LABELS).map(([stage, label]) => (
                  <option key={stage} value={stage}>{label}</option>
                ))}
              </select>
            </label>
          </div>
          <p className="text-xs text-[var(--muted)]">Unique stories across all captured sessions.</p>
          {summary.pr_check_error && <p role="status" className="text-sm" style={{ color: "var(--warn)" }}>{summary.pr_check_error}</p>}
        </section>
      )}
      </aside>

      <div className="min-w-0 space-y-6 lg:col-start-1 lg:row-start-1">
      {error && (
        <div className="panel p-4 text-sm" style={{ borderColor: "var(--danger)" }}>
          Couldn&apos;t load telemetry: <span className="mono text-xs">{error}</span>
        </div>
      )}

      {summary && summary.cards.length === 0 && (
        <div className="panel-flat p-5 text-sm text-[var(--muted)]">
          No user-story sessions captured yet. Start a session that mentions a ticket key (e.g.{" "}
          <code className="mono text-xs">PROJ-33</code>) with telemetry enabled.
        </div>
      )}

      {summary && summary.cards.length > 0 && (
        <div className="grid gap-4">
          {filteredCards.length === 0 && (
            <p className="panel-flat p-5 text-sm text-[var(--muted)]">No sessions match the selected filters.</p>
          )}
          {filteredCards.length > 0 && pagination}
          {pagedCards.map((card) => (
            <StoryCard key={card.session_id} card={card} />
          ))}
          {filteredCards.length > 0 && pagination}
        </div>
      )}
      </div>
      </div>
    </div>
  );
}

function Pagination({
  page,
  pageCount,
  pageSize,
  total,
  onPage,
  onPageSize,
}: {
  page: number;
  pageCount: number;
  pageSize: number;
  total: number;
  onPage: (page: number) => void;
  onPageSize: (size: number) => void;
}) {
  const first = (page - 1) * pageSize + 1;
  const last = Math.min(page * pageSize, total);
  return (
    <nav aria-label="Telemetry pagination" className="panel-flat flex flex-wrap items-center justify-between gap-3 px-4 py-3 text-sm">
      <span className="text-[var(--muted)]">
        Showing {first}–{last} of {total} sessions
      </span>
      <div className="flex flex-wrap items-center gap-3">
        <label className="flex items-center gap-2 text-[var(--muted)]">
          Per page
          <select className="field-input" value={pageSize} onChange={(event) => onPageSize(Number(event.target.value))}>
            {PAGE_SIZES.map((size) => <option key={size} value={size}>{size}</option>)}
          </select>
        </label>
        <button type="button" className="btn btn-secondary" disabled={page <= 1} onClick={() => onPage(page - 1)} aria-label="Previous page">
          ←
        </button>
        <span className="mono text-xs" aria-live="polite">Page {page} of {pageCount}</span>
        <button type="button" className="btn btn-secondary" disabled={page >= pageCount} onClick={() => onPage(page + 1)} aria-label="Next page">
          →
        </button>
      </div>
    </nav>
  );
}

function FlagBanner({ summary }: { summary: TelemetrySummary }) {
  const color = summary.enabled ? "var(--ok)" : "var(--warn)";
  return (
    <div className="panel-flat p-4 flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between text-sm" style={{ borderColor: color }}>
      <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:gap-4">
        <span className="badge self-start shrink-0" style={{ color, borderColor: color }}>
          {summary.enabled ? "● Enabled" : "○ Disabled"}
        </span>
        <span className="text-[var(--muted)] leading-relaxed">
          <code className="mono text-xs">HARNESS_TELEMETRY={summary.flag_value ?? "unset"}</code> in{" "}
          <code className="mono text-xs">.env</code>
          {summary.enabled
            ? " — hook events are being logged."
            : " — hook events are not being logged. Set it to 1 to capture new sessions."}
        </span>
      </div>
      <span className="mono text-xs text-[var(--muted)] shrink-0">Updated {summary.generated_at_ist}</span>
    </div>
  );
}

function StoryCard({ card }: { card: TelemetryCard }) {
  const [showPromptHistory, setShowPromptHistory] = useState(false);
  const inProgress = card.status === "in-progress";
  const idle = card.status === "idle";
  const statusColor = idle ? "var(--muted)" : inProgress ? "var(--warn)" : "var(--ok)";
  const overallDuration = card.session_duration_ms;
  // code-review normally runs as a skill; show it as an agent step only when it ran as a sub-agent.
  const codeReviewAgent = card.subagent_breakdown.some((agent) => agent.agent_name.toLowerCase() === "code-review");
  const agentStages = codeReviewAgent
    ? [...EXECUTION_STAGES.slice(0, 2), { label: "Code review", agents: ["code-review"] }, ...EXECUTION_STAGES.slice(2)]
    : EXECUTION_STAGES;
  const skillRows = [
    ...EXPECTED_SKILLS.map(
      (name) => card.skill_breakdown.find((skill) => skill.skill_name === name) ?? { skill_name: name, runs: 0, duration_ms: 0, duration_mins: 0 },
    ),
    ...card.skill_breakdown.filter((skill) => !EXPECTED_SKILLS.includes(skill.skill_name)),
  ];
  const stageExecutions = agentStages.map((stage) => {
    const ran = card.subagent_breakdown.filter((agent) => stage.agents.includes(agent.agent_name.toLowerCase()));
    return {
      label: stage.label,
      agents: stage.agents.map(
        (name) => ran.find((agent) => agent.agent_name.toLowerCase() === name) ?? { agent_name: name, runs: 0, duration_ms: 0, duration_mins: 0 },
      ),
      ranCount: ran.length,
      duration_ms: ran.reduce((total, agent) => total + agent.duration_ms, 0),
    };
  });

  return (
    <article className="panel-flat p-5 sm:p-6 space-y-5">
      <header className="grid grid-cols-[minmax(0,1fr)_auto] items-start gap-4">
        <div className="min-w-0">
          <h2 className="text-lg sm:text-xl font-bold tracking-tight">
            Story: <span style={{ color: "var(--accent)" }}>{card.story_keys.join(", ")}</span>
          </h2>
          <p className="mt-2 text-sm text-[var(--muted)] whitespace-normal break-words" title={card.story_prompt}>
            {card.story_prompt.length > 180 ? `${card.story_prompt.slice(0, 180)}…` : card.story_prompt}
          </p>
          <p className="mono text-xs text-[var(--muted)] mt-2">User: {card.user_id}</p>
        </div>
        <div className="flex flex-col items-end gap-2 text-right">
          <p className="text-xs leading-4 text-[var(--muted)]">Overall execution</p>
          <p className="mono text-xl sm:text-2xl leading-none font-bold tracking-tight whitespace-nowrap" style={{ color: "var(--ok)" }}>
            {formatDuration(card.session_duration_ms)}
          </p>
        </div>
      </header>

      <div className="border-t border-[var(--border-soft)]" />

      <div className="flex items-start gap-4 sm:gap-6">
      <dl className="grid min-w-0 flex-1 grid-cols-2 gap-x-4 gap-y-5 sm:gap-x-6">
        <Metric label="Manual review" value={formatDuration(card.manual_review_ms)} />
        <Metric label="Sub-agents" value={String(card.subagent_count)} />
        <Metric label="Skills" value={String(card.skill_count)} />
        <Metric label="Session start" value={formatSessionDate(card.session_start_ist)} small />
        <Metric label="Session end" value={formatSessionDate(card.session_end_ist)} small />
        <div className="min-w-0">
          <dt className="text-sm text-[var(--muted)] mb-2">Session status</dt>
          <dd>
            <span className="badge" style={{ color: statusColor, borderColor: statusColor }}>
              <span className="inline-block w-1.5 h-1.5 rounded-full mr-1" style={{ background: statusColor }} />
              {idle ? "Idle" : inProgress ? "In progress" : "Completed"}
            </span>
          </dd>
        </div>
        <div className="min-w-0">
          <dt className="text-sm text-[var(--muted)] mb-2">Current phase</dt>
          <dd>
            <span className="badge" style={{ color: "var(--accent)", borderColor: "var(--accent)" }}>
              {STAGE_LABELS[card.stage]}
            </span>
          </dd>
        </div>
      </dl>

      <div className="grid w-40 shrink-0 grid-cols-2 items-start gap-3 sm:w-44">
        <CalendarMetric label="Retries" value={card.retry_count === null ? "Not captured" : String(card.retry_count)} />
        <CalendarMetric label="Errors" value={card.error_count === null ? "Not captured" : String(card.error_count)} />
        <div className="col-span-2 w-20 justify-self-center flex flex-col items-center gap-2">
        <CalendarMetric label="Prompts" value={String(card.prompt_count)} />
        <button
          type="button"
          onClick={() => setShowPromptHistory(true)}
          className="text-xs underline underline-offset-4 text-[var(--muted)] hover:text-[var(--text)]"
          aria-label={`View history of ${card.prompt_count} prompts`}
        >
          View history
        </button>
        </div>
      </div>
      </div>

      <div className="border-t border-[var(--border-soft)]" />

      <section>
        <h3 className="text-base sm:text-lg font-bold mb-4">Agent execution breakdown</h3>
          <ul className="grid grid-cols-1 gap-x-5 gap-y-5 sm:grid-cols-2">
            {stageExecutions.map((stage) => {
              const width = overallDuration > 0 ? Math.min((stage.duration_ms / overallDuration) * 100, 100) : 0;
              return (
                <li key={stage.label}>
                  <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1 mb-2">
                    <span className={`text-sm font-semibold ${stage.ranCount === 0 ? "text-[var(--muted)]" : ""}`}>{stage.label}</span>
                    <span className="mono text-xs text-[var(--muted)]">{formatDuration(stage.duration_ms)}</span>
                  </div>
                  <div className="h-2.5 w-full overflow-hidden rounded-full" style={{ background: "var(--border)" }}>
                    <div
                      className="h-full rounded-full transition-all"
                      style={{ width: `${width}%`, background: "var(--ok)" }}
                      role="meter"
                      aria-label={`${stage.label} execution time`}
                      aria-valuemin={0}
                      aria-valuemax={100}
                      aria-valuenow={width}
                      aria-valuetext={`${formatDuration(stage.duration_ms)} of ${formatDuration(overallDuration)} overall execution`}
                    />
                  </div>
                  <ul className="mt-2 space-y-1">
                    {stage.agents.map((agent) => (
                      <li key={agent.agent_name} className={`flex items-baseline justify-between gap-2 text-xs ${agent.runs === 0 ? "text-[var(--muted-soft)]" : "text-[var(--muted)]"}`}>
                        <span className="mono truncate">{agent.agent_name}{agent.runs > 1 ? ` · ${agent.runs} runs` : ""}</span>
                        <span className="mono">{agent.runs === 0 ? "Not called" : formatDuration(agent.duration_ms)}</span>
                      </li>
                    ))}
                  </ul>
                </li>
              );
            })}
          </ul>
      </section>

      <section>
        <h3 className="text-base sm:text-lg font-bold mb-1">Skill execution breakdown</h3>
        <p className="text-xs text-[var(--muted)] mb-4">Skills run inside the calling agent, so times are estimates.</p>
        <ul className="grid grid-cols-1 gap-x-5 gap-y-5 sm:grid-cols-2">
          {skillRows.map((skill) => {
            const width = overallDuration > 0 ? Math.min((skill.duration_ms / overallDuration) * 100, 100) : 0;
            return (
              <li key={skill.skill_name}>
                <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1 mb-2">
                  <span className={`mono text-sm font-semibold ${skill.runs === 0 ? "text-[var(--muted)]" : ""}`}>
                    {skill.skill_name}{skill.runs > 1 ? ` · ${skill.runs} runs` : ""}
                  </span>
                  <span className="mono text-xs text-[var(--muted)]">{skill.runs === 0 ? "Not called" : `~${formatDuration(skill.duration_ms)}`}</span>
                </div>
                <div className="h-2.5 w-full overflow-hidden rounded-full" style={{ background: "var(--border)" }}>
                  <div
                    className="h-full rounded-full transition-all"
                    style={{ width: `${width}%`, background: "var(--accent)" }}
                    role="meter"
                    aria-label={`${skill.skill_name} estimated time`}
                    aria-valuemin={0}
                    aria-valuemax={100}
                    aria-valuenow={width}
                  />
                </div>
              </li>
            );
          })}
        </ul>
      </section>

      <NativeMetrics otel={card.otel} />

      <p className="mono text-[10px] text-[var(--muted-soft)] truncate" title={card.session_id}>
        Session ID: {card.session_id}
      </p>
      <PromptHistoryDialog
        open={showPromptHistory}
        card={card}
        onClose={() => setShowPromptHistory(false)}
      />
    </article>
  );
}

function PromptHistoryDialog({
  open,
  card,
  onClose,
}: {
  open: boolean;
  card: TelemetryCard;
  onClose: () => void;
}) {
  const [mounted, setMounted] = useState(false);

  useEffect(() => setMounted(true), []);
  useEffect(() => {
    if (!open) return;
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") onClose();
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open || !mounted) return null;

  return createPortal(
    <div
      className="fixed inset-0 z-[100] flex items-center justify-center bg-black/60 p-4 anim-fade-in"
      style={{ backdropFilter: "blur(2px)" }}
      onClick={onClose}
    >
      <section
        role="dialog"
        aria-modal="true"
        aria-labelledby={`prompt-history-title-${card.session_id}`}
        className="panel w-full max-w-2xl max-h-[85vh] flex flex-col anim-scale-in"
        onClick={(event) => event.stopPropagation()}
      >
        <header className="p-5 border-b border-[var(--border-soft)] flex items-start justify-between gap-4">
          <div>
            <h2 id={`prompt-history-title-${card.session_id}`} className="text-lg font-bold">
              Prompt history
            </h2>
            <p className="text-sm text-[var(--muted)] mt-1">
              {card.story_keys.join(", ")} · {card.prompt_count} prompt{card.prompt_count === 1 ? "" : "s"}
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="mono text-xs text-[var(--muted)] hover:text-[var(--text)] px-2 py-1"
            aria-label="Close prompt history"
          >
            Close
          </button>
        </header>
        <ol className="p-5 space-y-4 overflow-y-auto">
          {card.prompt_history.map((item, index) => (
            <li key={`${item.timestamp_ist}-${index}`} className="border-l-2 border-[var(--border)] pl-4">
              <div className="flex justify-between gap-3 mb-1">
                <span className="label-micro">Prompt {index + 1}</span>
                <time className="mono text-[10px] text-[var(--muted-soft)] shrink-0">{item.timestamp_ist}</time>
              </div>
              <p className="text-sm whitespace-pre-wrap break-words text-[var(--text)]">{item.prompt}</p>
            </li>
          ))}
          {card.prompt_history.length === 0 && (
            <li className="text-sm text-[var(--muted)]">No prompt history was captured for this session.</li>
          )}
        </ol>
      </section>
    </div>,
    document.body,
  );
}

function CalendarMetric({ label, value, compact = false }: { label: string; value: string; compact?: boolean }) {
  return (
    <div className="w-full min-w-0 overflow-hidden rounded-md border border-[var(--border)] text-center">
      <div className="py-1 px-1 text-[10px] font-semibold uppercase tracking-wide" style={{ background: "var(--accent-soft)", color: "var(--accent)" }}>
        {label}
      </div>
      <div className={`flex min-h-12 items-center justify-center break-words px-1 py-2 font-bold tabular-nums ${compact || value === "Not captured" ? "text-xs" : "text-2xl"}`}>
        {value}
      </div>
    </div>
  );
}

function NativeMetrics({ otel }: { otel: TelemetryOtel | null }) {
  return (
    <section>
      <div className="border-t border-[var(--border-soft)] mb-4" />
      <h3 className="text-base sm:text-lg font-bold mb-4">CLI native metrics (OTEL)</h3>
      {!otel ? (
        <p className="text-xs text-[var(--muted)]">
          Not captured — start the CLI with <span className="mono">scripts/copilot-otel.sh</span> to record tokens, AI credits and tool spans.
        </p>
      ) : (
        <>
          <dl className="grid grid-cols-2 gap-x-4 gap-y-4 sm:grid-cols-4">
            <Metric label="Tokens" value={otel.total_tokens.toLocaleString()} small />
            <Metric label="AI credits" value={String(otel.ai_credits)} small />
            <Metric label="LLM calls" value={`${otel.llm_calls} · ${formatDuration(otel.llm_duration_ms)}`} small />
            <Metric label="Tool calls" value={`${otel.tool_calls} (${otel.tool_errors} failed) · ${formatDuration(otel.tool_duration_ms)}`} small />
            <Metric label="Input" value={otel.input_tokens.toLocaleString()} small />
            <Metric label="Output" value={otel.output_tokens.toLocaleString()} small />
            <Metric label="Cache read" value={otel.cache_read_tokens.toLocaleString()} small />
            <Metric label="Cache write" value={otel.cache_write_tokens.toLocaleString()} small />
          </dl>
          <div className="mt-4 grid grid-cols-1 gap-x-6 gap-y-1 sm:grid-cols-2">
            <ul className="space-y-1">
              {otel.models.map((m) => (
                <li key={m.model} className="mono text-xs text-[var(--muted)]">
                  {m.model}: {m.calls} calls · {(m.input_tokens + m.output_tokens).toLocaleString()} tokens
                </li>
              ))}
            </ul>
            <ul className="space-y-1">
              {otel.tools.slice(0, 5).map((t) => (
                <li key={t.tool} className="mono text-xs text-[var(--muted)]">
                  {t.tool}: {t.calls}×{t.errors > 0 ? ` (${t.errors} failed)` : ""} · {formatDuration(t.duration_ms)}
                </li>
              ))}
            </ul>
          </div>
        </>
      )}
    </section>
  );
}

function Metric({ label, value, small = false }: { label: string; value: string; small?: boolean }) {
  return (
    <div className="min-w-0">
      <dt className="text-sm text-[var(--muted)] mb-1">{label}</dt>
      <dd className={`${small ? "mono text-xs sm:text-sm break-words" : "text-2xl sm:text-3xl font-bold"}`}>
        {value}
      </dd>
    </div>
  );
}
