import { NextResponse } from "next/server";
import { readVerdictJson } from "@/lib/verdictCloud";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  try {
    const board = await readVerdictJson<Record<string, unknown>>("verdict/schedule.json");
    if (!board) return NextResponse.json({ rows: [], error: "schedule is not published yet" });
    return NextResponse.json(board);
  } catch (err) {
    return NextResponse.json({ error: String(err) }, { status: 500 });
  }
}
