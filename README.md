# AI Starter Kit

> **9 agents · 9 skills · 3 prompts · 1 commit/PR review gate** — team-agnostic, adopt into your own repo / workspace.

An **AI harness accelerator**: a shared, team-agnostic agentic-engineering harness for AI-first
software delivery. Clone or fork this repo to bootstrap a new workstream repo with the same AI
coding agent conventions and guardrails used across your other repos — without inheriting any one
product's specific paths, repo names, or business logic. This is deliberately scoped to *the
harness* (agents, skills, guardrails, the story lifecycle) — it does not try to solve each team's
local dev experience (auth, environment profiles, IDE workspace layout); bring your own tooling for
that and let this kit focus on how AI agents work in your codebase.

Wherever a piece of content needed a real path, repo name, or ticket format to be useful, it ships here as a clearly marked placeholder for you
to fill in.

## Quick Start

**Just want to see it work (30 seconds)** — no customization, no placeholders filled in yet:

```bash
git clone <this-repo-url> my-new-repo && cd my-new-repo
pip install pre-commit && pre-commit install
```

Open the repo in an editor with an agent runtime that reads `.github/` (Claude Code, GitHub Copilot,
etc.) and try:

```
@ask "What agents and skills does this harness define?"
```

**Actually adopting this into a new workstream repo (~30 minutes)** — fill in the placeholders, wire
up your own repos/services, and read the real workflow end to end: see
[Getting Started / How to Adopt](#getting-started--how-to-adopt) below, then `ONBOARDING.md`.

**Prefer a guided UI over hand-editing files?** Run the onboarding dashboard instead of doing the
steps below by hand:

```bash
cd onboarding-ui && npm install && npm run dev
```

It's a local-only Next.js app that reads/writes the placeholder files for you with a diff preview
before every write, runs the real setup scripts with live streamed output, asks a few questions
about your stack to skip whatever doesn't apply to you, and flags which agents/skills/
scripts aren't relevant to your team so you can remove them. See `onboarding-ui/README.md`.

## Guardrails

This isn't just prompts — it ships one real safety mechanism, borrowed from the same idea as tool
guardrails in other agent harnesses:

- **Commit/PR review gate** (`.github/hooks/story-mode-review-gate.json` +
  `.github/instructions/story-mode-review-gate.instructions.md`) — `@git` must stop and show you the
  diff/PR before `git commit`, `git push`, or `terraform apply`. It is a **soft gate**: most agent
  runtimes have no technical way to block a tool call, so the real enforcement is your editor's native
  per-command terminal confirmation. **Never add those commands to an auto-approve allowlist** — doing
  so silently defeats the only backstop this harness has. Full explanation:
  `.github/hooks/STORY_MODE_REVIEW_GATE.md` § Real interception vs. soft gates.
- **Read-only reference directories** — the placement-rules pattern in
  `.github/instructions/global.instructions.md` lets you mark a directory (a POC, a cloned dependency
  repo, generated code) as never-edit; agents are instructed to read it for context and never propose
  changes to it.

## Architecture at a Glance

```
.github/
├── agents/        9 named agents — the story lifecycle (intake → plan → implement → test → close)
├── skills/        9 on-demand multi-step procedures agents invoke
├── prompts/       3 one-shot "/" templates (blast-radius, change-spec, trace-flow)
├── hooks/         the commit/PR review gate spec — see Guardrails above
└── instructions/  always-on + path-scoped rules agents load automatically
scripts/           multi-repo clone/pull — gets a workstream's real repos onto disk for agents to act on
config/            repos.json — single source of truth for which repos this harness manages
onboarding-ui/     local-only guided setup dashboard — the click-through alternative to this checklist
atlassian_client/  reusable Jira + Confluence (read-only) Cloud API client + NL CLI agent
memories/          convention for durable repo indexes + ephemeral per-story checkpoints
```

**Adapting to a non-Claude-Code runtime:** the exact file formats here (`*.agent.md` frontmatter,
`SKILL.md` files) are Claude-Code-shaped. If your workstream standardizes on a different agent
runtime (GitHub Copilot custom instructions, Cursor `.cursor/rules`, etc.), the *pattern* — markdown
instructions scoped by path (`applyTo`), a small set of named multi-step workflows, a soft commit/PR
review gate — is what's worth porting, not the literal file layout. Treat everything under `.github/`
as a reference implementation of that pattern, not a required format.

## What's Included

| Path | Purpose |
|---|---|
| `.github/agents/` | Named AI agents (`@ask`, `@story`, `@intake`, `@implement`, `@git`, `@test`, `@verify`, `@doc-sync`, `@orchestrator`) that define the story lifecycle: intake → plan → approve → implement → test → review → close. |
| `.github/skills/` | Reusable multi-step procedures agents invoke on demand (`plan-story`, `pr-manager`, `code-review`, `address-pr-comments`, `grill-me`, `handoff`, `doc-sync`, `epic-drift-check`, `generate-test-suite`). |
| `.github/prompts/` | Reusable one-shot prompt templates (`blast-radius`, `change-spec`, `trace-flow`) invoked with `/`. |
| `.github/hooks/` | The story-mode commit review gate — a spec for a pre-commit approval surface, plus an honest explanation of what actually enforces it in your agent runtime. |
| `.github/instructions/` | Always-on and path-scoped rules (`applyTo` patterns) agents load automatically: global conventions, IaC conventions, worker/lambda conventions, the review-gate rule. |
| `scripts/` | Multi-repo clone/pull — the substrate that gets a multi-repo workstream's real code onto disk so path-scoped instructions and agents have something real to act on. |
| `config/repos.json` | Single source of truth for cloned repos and optional per-repo UI/service layer paths whose main-checkout dependencies are linked into story worktrees. |
| `onboarding-ui/` | Local-only Next.js dashboard that turns this README's adoption checklist and `ONBOARDING.md`'s setup steps into a click-through flow — diff preview before every write, live-streamed script execution, and a stack-aware "Recommended Resources" panel. `cd onboarding-ui && npm install && npm run dev`. |
| `atlassian_client/` | A reusable, env-var-configured Python client for the Jira Cloud REST/Agile APIs and read-only Confluence Cloud search/page-content, sharing one Atlassian token, with a natural-language CLI agent — only relevant if your team tracks tickets in Jira Cloud; optional and removable otherwise. |
| `memories/` | The convention (not the content) for durable per-repo indexes (`memories/repo/`) and ephemeral per-story checkpoints (`memories/session/`) that agents read/write. |
| `harness-engineering.md` | The methodology behind this harness — principles, context-rot failure modes, and a worked example of applying them. |
| `STORY-IMPLEMENTATION-GUIDE.md` | How to actually run a story through the agent workflow, phase by phase. |
| `ONBOARDING.md` | New-teammate setup guide — tooling prerequisites, one-time setup, daily workflow. |

## What's Deliberately Not Included

Scaffolding skills that are inherently tied to one codebase's exact file layout (e.g. "add a new
endpoint," "add a new screen," "add a new feature toggle") were left out — write your own once your
own architecture stabilizes, using the included skills as a format reference. Anything referencing a
specific product's business logic, real repo names, or a specific company's infrastructure was
excluded outright rather than half-genericized.

## Getting Started / How to Adopt

1. **Clone or fork this repo** as the starting point for your new workstream repo.
2. **Fill in the placeholders.** Several files ship with template content marked by a `GENERICIZED
   TEMPLATE` or `TEMPLATE` comment at the top — search for that string to find all of them. At minimum:
   - `.github/instructions/global.instructions.md` — replace the placeholder Sensor Dispatch Table
     with your own services' real file globs and test/lint commands.
   - `.pre-commit-config.yaml` — replace the `<service>` / `<iac-repo-prefix>` placeholders in each
     hook's `files:` pattern with your own repo layout.
   - `.talismanrc` — run `talisman -i` once you have real files to ignore; don't hand-write checksums.
   - `CODEOWNERS` — fill in your team's real GitHub handles/groups.
   - `config/repos.json` — fill in your own GitHub org and repo list (by hand, or run
     `./scripts/clone-repos.sh --select --org <your-org>` to populate it via the GitHub CLI). This
     single file drives `clone-repos.sh` and `pull-all.sh` — no need to edit those scripts directly.
   - `atlassian_client/fetch_my_stories.py` / `fetch_sprint_stories.py` — fill in your own board ID/project
     key, or delete them if you don't use Jira boards this way.
   - `.github/workflows/ci.yml` — replace the placeholder steps with your real lint/test commands.
3. **Set up your environment**: copy `.env.template` (create your own — this kit doesn't ship product
   env vars) to `.env`, then see `ONBOARDING.md` for the full one-time setup.
4. **Read `STORY-IMPLEMENTATION-GUIDE.md`** to understand how a story actually flows through
   `@intake` → `@story` → `@implement` → `@test`/`@verify`/`@git` → `@doc-sync`.
5. **Start writing your own `specs/`** — the agents and skills here assume a `specs/<domain>/...`
   tree exists (constitutions, API contracts, data models, feature inventory); none of that product
   content ships in this kit, since it's inherently yours to write.

## Hook event telemetry (`HARNESS_TELEMETRY`)

Per-session telemetry for story runs. The Copilot CLI already records every session (hook invocations,
tool calls, sub-agents, per-call token usage) in `~/.copilot/session-state/<session-id>/events.jsonl`, so
nothing is copied into this repo. A hook only keeps an **index** of which sessions are user stories; the
cards are rebuilt from those sessions' events and shown on the **Telemetry** page of the onboarding UI.
Python 3.9+ standard library only (plus `gh` on the PATH); no OTEL SDK or collector is needed.

### Enable and run

1. Copy `.env.example` to `.env` and set `HARNESS_TELEMETRY=1` (`0` or missing stops new sessions from being
   indexed; the flag is read on every event, so no restart is needed).
2. Run the CLI as usual (e.g. `copilot --agent story`).
3. View results with `python3 .github/hooks/telemetry_summary.py` (add `--json` for JSON)
   or the `/telemetry` page (refreshes every 30 seconds).
4. Optional, once: `python3 .github/hooks/story_sessions.py backfill` indexes this repo's earlier story
   sessions that are still in `~/.copilot/session-state` (set `COPILOT_HOME` if the CLI home is elsewhere).

### How capture works

- `.github/hooks/logger.json` registers `.github/hooks/log_hook.py` for the session, prompt, agent, sub-agent
  and tool events. For each event the hook decides whether the session is a **user-story session**: a prompt
  mentions `@story` or a JIRA-style key (e.g. `PROJ-123`), or the `story` agent runs. The first time it sees one,
  it appends `{session_id, user_id (from gh), story_keys, first_seen}` to `logs/story-sessions.jsonl`. Other
  sessions are ignored. On `sessionEnd` it records the end time and exports the session (see below).
- `.github/hooks/story_sessions.py` reads an indexed session's `events.jsonl`: the `hook.start` events are
  turned back into the same hook rows (events, agent ids, tool calls, timestamps) the card logic uses, and the
  `session.usage_record`, `session.usage_checkpoint` and `tool.execution_*` events give tokens, AI credits,
  models, LLM calls and per-tool calls/failures/latency for the whole session, sub-agents included.
- Session status, phase and manual-review time are derived from those rows by `telemetry_summary.py`; the
  collective result is also written to `logs/session-metrics.json`.

```
~/.copilot/session-state/<session-id>/events.jsonl   written by the Copilot CLI (source of every metric)
logs/story-sessions.jsonl                            index of story sessions (the only thing the hook writes)
logs/session-metrics.json                            collective card data, keyed by session id
logs/outbox/                                         undelivered central-store payloads (optional export)
```

An indexed session whose folder was removed from `~/.copilot/session-state` is skipped. `logs/` is
gitignored because it holds user ids.

### What each story card shows

- **Header:** story key(s), the opening request (the first `@story` prompt, else the first prompt that
  contains the key), GitHub user, overall execution, session start/end (IST), session status
  (**In progress**, **Idle**, **Completed**) and the **current phase**.
- **Overall execution** counts active time only: gaps over 30 minutes between events are dropped, and
  the end time is the last activity rather than `sessionEnd`.
- **Manual review** is the time between the agent stopping and your next prompt (waits over 30 minutes
  count as idle). A wait still in progress counts while it is within 30 minutes.
- **Agent execution breakdown:** only sub-agents the `story` agent launched, grouped by unique name with
  run counts: Intake (`intake`), Implementation (`implement`), Verify (`verify`) and Git (`git`).
  Steps that have not run show **Not called**. `code-review` appears here only if it ran as a sub-agent.
- **Skill execution breakdown:** `skill` tool calls such as `plan-story` and `code-review`, with a skill
  count. Skills emit no start/stop events, so each time is an estimate: from the skill call to the next
  sub-agent start, agent stop, prompt or skill call.
- **Current phase** is inferred from sub-agents, skills and tool use (`plans/` and `codebase/` edits,
  `git commit/push`, `gh pr create`) and never moves backwards. A PR verified through `gh` in the repos
  configured in `config/repos.json` takes precedence; failed verification shows **Unavailable**. A
  session ending does not itself mean the story is complete.
- **Retries / errors:** retries are repeated failed tool calls with the same tool and arguments in the
  same agent scope; errors are recorded tool-failure events. Sessions without tool events show
  **Not captured**.
- **Prompts:** count plus a history popup. Cards can be filtered by user, story and stage.
- **CLI native metrics:** tokens (input/output/cache), AI credits, models, LLM calls and latency,
  and per-tool calls, failures and latency, taken from the session's usage events in `events.jsonl`.

Sessions are associated with ticket keys found in prompts; multiple sessions for the same story remain
separate cards.

### Central store: FastAPI + Postgres + Grafana (optional)

When a session ends, `.github/hooks/telemetry_export.py` sends the metrics of that
completed session to the ingest API in `telemetry-service/`, which upserts them into Postgres. Grafana
reads only that database, so it shows **completed sessions only**, in a layout similar to the UI cards.

- **PII:** the user id is never sent or stored. The hook replaces it with `u_<12 hex of HMAC-SHA256>` using
  `TELEMETRY_USER_SALT` (share one salt across the team so a person maps to one pseudonym; without it
  every user is `u_anonymous`). The API drops unknown fields and rejects any `user_ref` that is not a
  masked value, and Postgres has a matching `CHECK`. Prompts and prompt history are not sent; the story
  title (first prompt) is sent with emails and the user id scrubbed, so avoid secrets in prompts.
- **Enable:** set `TELEMETRY_API_URL`, `TELEMETRY_API_KEY` and `TELEMETRY_USER_SALT` in `.env` (see
  `.env.example`). Unset means no export. Failed deliveries wait in `logs/outbox/` and are retried at the
  next session end or with `python3 .github/hooks/telemetry_export.py flush`.
- **Run the stack:** see [`telemetry-service/README.md`](telemetry-service/README.md).

## Contributing

See `CONTRIBUTING.md` for how to propose changes to the shared harness while keeping it portal-agnostic.
