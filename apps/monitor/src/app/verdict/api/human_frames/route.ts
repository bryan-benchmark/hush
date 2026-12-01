import { NextRequest, NextResponse } from "next/server";
import { saveVerdictFrames } from "@/lib/verdictCloud";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function POST(req: NextRequest) {
  try {
    const body = await req.json();
    const saved = await saveVerdictFrames(body);
    return NextResponse.json(saved);
  } catch (err) {
    return NextResponse.json({ ok: false, error: err instanceof Error ? err.message : String(err) }, { status: 400 });
  }
}
