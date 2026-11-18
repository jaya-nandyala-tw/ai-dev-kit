"use client";

import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { fetchTelemetry } from "@/lib/apiClient";
import type { TelemetryCard, TelemetryOtel, TelemetryStage, TelemetrySummary } from "@/types";

const REFRESH_MS = 30_000;
const PAGE_SIZES = [1, 2, 3, 5, 10];
const DEFAULT_PAGE_SIZE = 1;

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
// re-derived from local hook, OTel, and Copilot session logs on every poll.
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
    <div className="tele-scope max-w-7xl mx-auto space-y-8 anim-fade-in-up">
      <div>
        <p className="label-micro mb-2">Telemetry</p>
        <h1 className="text-2xl sm:text-3xl font-bold tracking-tight mb-3 max-w-2xl">Agent sessions.</h1>
        <p className="text-base text-[var(--muted)] max-w-2xl">
          Story cards combine CLI hook events, Copilot Chat session logs and OTel spans for this repository. Refreshes every {REFRESH_MS / 1000}s.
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
        <label className="flex items-center gap-2 whitespace-nowrap text-[var(--muted)]">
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
  const otelOnly = card.source === "otel-only";
  const hookDetailsUnavailable = card.source !== "hook-events";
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

  const AVATAR_COLORS = ["#e8563f", "#6dbbb3", "#f5b83d", "#5b7fd6", "#b0764f"];
  const share = (ms: number) => (overallDuration > 0 ? Math.min(Math.round((ms / overallDuration) * 100), 100) : 0);

  return (
    <article className="tele-card">
      <header className="tele-head grid gap-5 p-5 sm:p-7 lg:grid-cols-[minmax(0,1fr)_17rem]">
        <div className="min-w-0 space-y-4">
          <div className="flex flex-wrap items-center gap-2">
            {card.story_keys.map((key) => (
              <span key={key} className="badge" style={{ color: "var(--t-coral)", borderColor: "var(--t-coral)" }}>
                {key}
              </span>
            ))}
            {hookDetailsUnavailable && (
              <span className="badge text-[var(--muted)]" style={{ background: "var(--t-card)" }}>
                {otelOnly ? "OTel only" : "Copilot Chat"}
              </span>
            )}
            <span className="badge" style={{ color: statusColor, borderColor: statusColor, background: "var(--t-card)" }}>
              <span className="inline-block h-1.5 w-1.5 rounded-full" style={{ background: statusColor }} />
              {idle ? "Idle" : inProgress ? "In progress" : "Completed"}
            </span>
            <span className="badge text-[var(--muted)]" style={{ background: "var(--t-card)" }}>Phase · {STAGE_LABELS[card.stage]}</span>
          </div>
          <h2 className="tele-serif break-words text-base font-bold leading-snug sm:text-lg" title={card.story_prompt}>
            {card.story_prompt.length > 160 ? `${card.story_prompt.slice(0, 160)}…` : card.story_prompt}
          </h2>
          <p className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm text-[var(--muted)]">
            <span className="flex items-center gap-2">
              <span className="tele-avatar" style={{ background: "var(--t-teal)", height: 24, width: 24, fontSize: 11 }}>{card.user_id.slice(0, 1)}</span>
              {card.user_id}
            </span>
            <span aria-hidden>·</span>
            <span>{formatSessionDate(card.session_start_ist)} → {formatSessionDate(card.session_end_ist)}</span>
          </p>
        </div>

        <div className="tele-hero p-5">
          <svg className="pointer-events-none absolute -right-6 -top-6 opacity-30" width="150" height="150" viewBox="0 0 150 150" fill="none" aria-hidden>
            <circle cx="95" cy="55" r="62" stroke="#fff" strokeWidth="10" />
            <circle cx="95" cy="55" r="42" stroke="#f5b83d" strokeWidth="10" />
            <circle cx="95" cy="55" r="22" stroke="#fff" strokeWidth="10" />
          </svg>
          <p className="relative text-xs font-medium uppercase tracking-widest opacity-80">
            {hookDetailsUnavailable ? "Observed agent activity" : "Overall execution"}
          </p>
          <p className="tele-serif relative mt-2 whitespace-nowrap text-3xl font-bold leading-none sm:text-4xl">
            {formatDuration(card.session_duration_ms)}
          </p>
          <p className="relative mt-3 text-xs opacity-80">
            {otelOnly ? "Sum of invocation spans; not full conversation duration" : "Active time, idle gaps excluded"}
          </p>
        </div>
      </header>

      <div className="space-y-6 p-5 sm:p-7">
        <section className="tele-soft-panel px-4 pb-5 pt-8 sm:px-6" aria-label="Session metrics">
          <dl className="grid grid-cols-2 gap-x-4 gap-y-8 sm:grid-cols-3 lg:grid-cols-6">
            <Kpi label="Manual review" value={hookDetailsUnavailable ? "–" : formatDuration(card.manual_review_ms)} hint={hookDetailsUnavailable ? "Not captured" : undefined} color="#e8563f" glyph="M" />
            <Kpi label="Sub-agents" value={hookDetailsUnavailable ? "–" : String(card.subagent_count)} hint={hookDetailsUnavailable ? "Not captured" : undefined} color="#6dbbb3" glyph="A" />
            <Kpi label="Skills" value={hookDetailsUnavailable ? "–" : String(card.skill_count)} hint={hookDetailsUnavailable ? "Not captured" : undefined} color="#f5b83d" glyph="S" />
            <Kpi label="Retries" value={card.retry_count === null ? "–" : String(card.retry_count)} hint={card.retry_count === null ? "Not captured" : undefined} color="#5b7fd6" glyph="R" />
            <Kpi label="Errors" value={card.error_count === null ? "–" : String(card.error_count)} hint={card.error_count === null ? "Not captured" : undefined} color="#c4383d" glyph="E" tone={card.error_count ? "danger" : undefined} />
            <Kpi label={otelOnly ? "Agent invocations" : "Prompts"} value={String(card.prompt_count)} color="#b0764f" glyph="P">
              {!otelOnly && (
                <button
                  type="button"
                  onClick={() => setShowPromptHistory(true)}
                  className="mt-1 text-xs underline underline-offset-4 text-[var(--muted)] hover:text-[var(--text)]"
                  aria-label={`View history of ${card.prompt_count} prompts`}
                >
                  View history
                </button>
              )}
            </Kpi>
          </dl>
        </section>

        {hookDetailsUnavailable ? (
          <p className="text-sm text-[var(--muted)]">
            {otelOnly
              ? "Prompt text, session-end events, stage, sub-agent, skill, retry, and manual-review details are not part of this OTel-only record."
              : "Stage, sub-agent, skill, retry, and manual-review details are not part of the local Copilot Chat session log."}
          </p>
        ) : <div className="grid gap-8 lg:grid-cols-2">
          <section aria-label="Agent execution breakdown">
            <h3 className="tele-serif mb-4 text-xl font-bold">Sub-agents</h3>
            <ul className="space-y-3">
              {stageExecutions.map((stage, index) => {
                const done = stage.ranCount > 0;
                const hasDuration = stage.duration_ms > 0;
                const percent = share(stage.duration_ms);
                return (
                  <li key={stage.label} className="tele-row p-3.5">
                    <div className="flex items-center gap-3">
                      <span className="tele-avatar" style={{ background: done ? AVATAR_COLORS[index % AVATAR_COLORS.length] : "var(--border)" }}>
                        {stage.label.slice(0, 1)}
                      </span>
                      <div className="min-w-0 flex-1">
                        <p className={`text-sm font-bold ${done ? "" : "text-[var(--muted)]"}`}>{stage.label}</p>
                        {stage.agents.map((agent) => (
                          <p key={agent.agent_name} className="mono truncate text-[11px] text-[var(--muted-soft)]">
                            {agent.agent_name}{agent.runs > 0 ? ` · ${agent.runs} run${agent.runs > 1 ? "s" : ""}` : ""}
                          </p>
                        ))}
                      </div>
                      <div className="text-right">
                        <p className={`mono text-sm font-bold ${done ? "" : "text-[var(--muted-soft)]"}`}>
                          {done ? hasDuration ? formatDuration(stage.duration_ms) : "Observed" : "Not called"}
                        </p>
                        {done && <p className="text-[11px] text-[var(--muted)]">
                          {hasDuration ? `${percent}% of session` : "Duration unavailable"}
                        </p>}
                      </div>
                    </div>
                    <div className="mt-3 h-1.5 w-full overflow-hidden rounded-full" style={{ background: "var(--border-soft)" }}>
                      <div
                        className="h-full rounded-full transition-all"
                        style={{ width: `${percent}%`, background: AVATAR_COLORS[index % AVATAR_COLORS.length] }}
                        role="meter"
                        aria-label={`${stage.label} execution time`}
                        aria-valuemin={0}
                        aria-valuemax={100}
                        aria-valuenow={percent}
                        aria-valuetext={`${formatDuration(stage.duration_ms)} of ${formatDuration(overallDuration)} overall execution`}
                      />
                    </div>
                  </li>
                );
              })}
            </ul>
          </section>

          <section aria-label="Skill execution breakdown">
            <h3 className="tele-serif mb-1 text-xl font-bold">Skills</h3>
            <p className="mb-4 text-xs text-[var(--muted)]">Skills run inside the calling agent, so times are estimates.</p>
            <ul className="space-y-3">
              {skillRows.map((skill, index) => {
                const done = skill.runs > 0;
                const percent = share(skill.duration_ms);
                const color = AVATAR_COLORS[(index + 2) % AVATAR_COLORS.length];
                return (
                  <li key={skill.skill_name} className="tele-row p-3.5">
                    <div className="flex items-center gap-3">
                      <span className="tele-avatar" style={{ background: done ? color : "var(--border)" }}>{skill.skill_name.slice(0, 1)}</span>
                      <div className="min-w-0 flex-1">
                        <p className={`mono truncate text-sm font-bold ${done ? "" : "text-[var(--muted)]"}`}>{skill.skill_name}</p>
                        {skill.runs > 1 && <p className="text-[11px] text-[var(--muted-soft)]">{skill.runs} runs</p>}
                      </div>
                      <div className="text-right">
                        <p className={`mono text-sm font-bold ${done ? "" : "text-[var(--muted-soft)]"}`}>
                          {done ? `~${formatDuration(skill.duration_ms)}` : "Not called"}
                        </p>
                        {done && <p className="text-[11px] text-[var(--muted)]">{percent}% of session</p>}
                      </div>
                    </div>
                    <div className="mt-3 h-1.5 w-full overflow-hidden rounded-full" style={{ background: "var(--border-soft)" }}>
                      <div
                        className="h-full rounded-full transition-all"
                        style={{ width: `${percent}%`, background: color }}
                        role="meter"
                        aria-label={`${skill.skill_name} estimated time`}
                        aria-valuemin={0}
                        aria-valuemax={100}
                        aria-valuenow={percent}
                      />
                    </div>
                  </li>
                );
              })}
            </ul>
          </section>
        </div>}

        <NativeMetrics otel={card.otel} source={card.source} />

        <p className="mono truncate text-[10px] text-[var(--muted-soft)]" title={card.session_id}>
          Session ID: {card.session_id}
        </p>
      </div>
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

function Kpi({
  label,
  value,
  hint,
  tone,
  color,
  glyph,
  children,
}: {
  label: string;
  value: string;
  hint?: string;
  tone?: "danger";
  color: string;
  glyph: string;
  children?: React.ReactNode;
}) {
  return (
    <div className="tele-tile min-w-0 px-3 pb-3 pt-5 text-center">
      <span className="tele-tile-icon" style={{ background: color }} aria-hidden>{glyph}</span>
      <dt className="text-xs font-bold">{label}</dt>
      <dd className="mt-2 flex flex-col items-center">
        <span className="tele-serif text-2xl font-bold tabular-nums leading-tight" style={tone === "danger" ? { color: "var(--danger)" } : undefined}>
          {value}
        </span>
        {hint && <span className="text-[11px] text-[var(--muted-soft)]">{hint}</span>}
        {children}
      </dd>
    </div>
  );
}

function NativeMetrics({ otel, source }: { otel: TelemetryOtel | null; source: TelemetryCard["source"] }) {
  const isOtelOnly = source === "otel-only";
  return (
    <details className="tele-hero">
      <summary className="relative flex cursor-pointer flex-wrap items-center justify-between gap-2 px-5 py-4">
        <span className="tele-serif text-lg font-bold">
          {isOtelOnly ? "Copilot Chat native metrics (OTEL)" : "Copilot Chat usage"}
        </span>
        <span className="mono text-xs opacity-90">
          {otel ? `${otel.total_tokens.toLocaleString()} tokens · ${otel.ai_credits === null ? "AI credits unavailable" : `${otel.ai_credits} credits`}` : "Not captured"}
        </span>
      </summary>
      <div className="relative bg-[var(--t-card)] p-5 text-[var(--text)]">
      {!otel ? (
        <p className="text-xs text-[var(--muted)]">
          Not captured — enable the VS Code Copilot Chat OTel exporter or start the CLI with <span className="mono">scripts/copilot-otel.sh</span>.
        </p>
      ) : (
        <>
          <dl className="grid grid-cols-2 gap-x-4 gap-y-4 sm:grid-cols-4">
            <Metric label="Tokens" value={otel.total_tokens.toLocaleString()} small />
            <Metric label="AI credits" value={otel.ai_credits === null ? "Not available" : String(otel.ai_credits)} small />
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
      </div>
    </details>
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
