#!/usr/bin/env bash
# Launch the Copilot CLI with native OTEL export (spans + metrics) to logs/otel-spool/,
# only when HARNESS_TELEMETRY=1 in .env. Starts the `story` agent by default;
# extra args are passed through to `copilot` (pass --agent <name> to override).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
flag="$(grep -E '^HARNESS_TELEMETRY=' "$ROOT/.env" 2>/dev/null | tail -n1 | cut -d= -f2 | tr -d ' "'"'" || true)"
if [ "$flag" = "1" ]; then
  mkdir -p "$ROOT/logs/otel-spool"
  # Raw export per CLI process; session_store.py splits it into logs/active/<session-id>/otel.jsonl.
  export COPILOT_OTEL_FILE_EXPORTER_PATH="$ROOT/logs/otel-spool/$(date +%Y%m%dT%H%M%S)-$$.jsonl"
fi
for arg in "$@"; do
  case "$arg" in --agent|--agent=*) exec copilot "$@" ;; esac
done
exec copilot --agent story "$@"
