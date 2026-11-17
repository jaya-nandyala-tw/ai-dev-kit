import { execFile } from "node:child_process";
import { promisify } from "node:util";
import { REPO_ROOT } from "./paths";
import type { TelemetrySummary } from "@/types";

const execFileAsync = promisify(execFile);

// Metrics are computed by .github/hooks/telemetry_summary.py — the same script the @telemetry
// agent runs — so the CLI cards and these UI cards can never disagree.
export async function readTelemetrySummary(): Promise<TelemetrySummary> {
  const { stdout } = await execFileAsync("python3", [".github/hooks/telemetry_summary.py", "--json", "--verify-prs", "--out", "logs/session-metrics.json"], {
    cwd: REPO_ROOT,
    timeout: 120_000,
    maxBuffer: 20 * 1024 * 1024,
  });
  return JSON.parse(stdout) as TelemetrySummary;
}
