"use client";

import { useEffect, useState } from "react";
import { createPortal } from "react-dom";
import { fetchTelemetry } from "@/lib/apiClient";
import type { TelemetryCard, TelemetryStage, TelemetrySummary } from "@/types";

const REFRESH_MS = 30_000;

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
const EXECUTION_STAGES = [
  { label: "Intake", agents: ["intake"] },
  { label: "Planning", agents: ["plan", "plan-story"] },
  { label: "Implementation", agents: ["implement"] },
  { label: "Review", agents: ["verify", "review", "code-review", "security-review"] },
  { label: "PR", agents: ["git", "pr-manager"] },
];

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
// re-derived from logs/copilot-hooks.jsonl on every poll, so new story sessions appear automatically.
export default function TelemetryPage() {
  const [summary, setSummary] = useState<TelemetrySummary | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [storyFilter, setStoryFilter] = useState("");
  const [userFilter, setUserFilter] = useState("");
  const [stageFilter, setStageFilter] = useState("");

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

  return (
    <div className="max-w-7xl mx-auto space-y-8 anim-fade-in-up">
      <div>
        <p className="label-micro mb-2">Telemetry</p>
        <h1 className="text-2xl sm:text-3xl font-bold tracking-tight mb-3 max-w-2xl">User story sessions.</h1>
        <p className="text-base text-[var(--muted)] max-w-2xl">
          One card per agent session that worked on a user story, computed from{" "}
          <code className="mono text-xs">logs/copilot-hooks.jsonl</code>. Refreshes every {REFRESH_MS / 1000}s.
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
              <select className="field-input w-full" value={userFilter} onChange={(event) => setUserFilter(event.target.value)}>
                <option value="">All users</option>
                {userIds.map((userId) => <option key={userId} value={userId}>{userId}</option>)}
              </select>
            </label>
            <label className="block text-sm space-y-1">
              <span className="block text-[var(--muted)]">Filter by user story</span>
              <select className="field-input w-full" value={storyFilter} onChange={(event) => setStoryFilter(event.target.value)}>
                <option value="">All stories</option>
                {storyKeys.map((key) => <option key={key} value={key}>{key}</option>)}
              </select>
            </label>
            <label className="block text-sm space-y-1">
              <span className="block text-[var(--muted)]">Filter by story stage</span>
              <select className="field-input w-full" value={stageFilter} onChange={(event) => setStageFilter(event.target.value)}>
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
          {filteredCards.map((card) => (
            <StoryCard key={card.session_id} card={card} />
          ))}
        </div>
      )}
      </div>
      </div>
    </div>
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
  const statusColor = inProgress ? "var(--warn)" : "var(--ok)";
  const overallDuration = card.session_duration_ms;
  const stageExecutions = EXECUTION_STAGES.map((stage) => {
    const agents = card.subagent_breakdown.filter((agent) => stage.agents.includes(agent.agent_name.toLowerCase()));
    return {
      label: stage.label,
      duration_ms: agents.reduce((total, agent) => total + agent.duration_ms, 0),
      runs: agents.reduce((total, agent) => total + agent.runs, 0),
    };
  });
  const otherExecutions = card.subagent_breakdown
    .filter((agent) => !EXECUTION_STAGES.some((stage) => stage.agents.includes(agent.agent_name.toLowerCase())))
    .map((agent) => ({ label: agent.agent_name, duration_ms: agent.duration_ms, runs: agent.runs }));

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
        <Metric label="Session start" value={formatSessionDate(card.session_start_ist)} small />
        <Metric label="Session end" value={formatSessionDate(card.session_end_ist)} small />
        <div className="min-w-0">
          <dt className="text-sm text-[var(--muted)] mb-2">Session status</dt>
          <dd>
            <span className="badge" style={{ color: statusColor, borderColor: statusColor }}>
              <span className="inline-block w-1.5 h-1.5 rounded-full mr-1" style={{ background: statusColor }} />
              {inProgress ? "In progress" : "Completed"}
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
          <ul className="grid grid-cols-2 gap-x-5 gap-y-4">
            {[...stageExecutions, ...otherExecutions].map((agent) => {
              const width = overallDuration > 0 ? Math.min((agent.duration_ms / overallDuration) * 100, 100) : 0;
              return (
                <li key={agent.label}>
                  <div className="flex flex-wrap items-baseline justify-between gap-x-2 gap-y-1 mb-2">
                    <span className={`text-sm font-semibold ${agent.runs === 0 ? "text-[var(--muted)]" : ""}`}>{agent.label}</span>
                    <span className="mono text-xs text-[var(--muted)]">
                      {formatDuration(agent.duration_ms)}
                      {agent.runs > 1 && <span className="text-xs"> · {agent.runs} runs</span>}
                    </span>
                  </div>
                  <div className="h-2.5 w-full overflow-hidden rounded-full" style={{ background: "var(--border)" }}>
                    <div
                      className="h-full rounded-full transition-all"
                      style={{ width: `${width}%`, background: "var(--ok)" }}
                      role="meter"
                      aria-label={`${agent.label} execution time`}
                      aria-valuemin={0}
                      aria-valuemax={100}
                      aria-valuenow={width}
                      aria-valuetext={`${formatDuration(agent.duration_ms)} of ${formatDuration(overallDuration)} overall execution`}
                    />
                  </div>
                  {agent.runs === 0 && <p className="mt-1 text-[10px] text-[var(--muted)]">No execution recorded</p>}
                </li>
              );
            })}
          </ul>
      </section>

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
