import { NextResponse } from "next/server";
import { readVerdictTriage } from "@/lib/verdictCloud";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  try {
    const triage = await readVerdictTriage();
    if (!triage) return NextResponse.json({ sessions: [], error: "no verdict chunk published" });
    return NextResponse.json(triage);
  } catch (err) {
    return NextResponse.json({ error: String(err) }, { status: 500 });
  }
}
