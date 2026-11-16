import { NextResponse } from "next/server";
import { readTelemetrySummary } from "@/lib/telemetry";

export const dynamic = "force-dynamic";

export async function GET() {
  try {
    return NextResponse.json(await readTelemetrySummary());
  } catch (err) {
    return NextResponse.json({ error: err instanceof Error ? err.message : String(err) }, { status: 500 });
  }
}
