import { NextResponse } from "next/server";
import { readVerdictJson } from "@/lib/verdictCloud";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  try {
    const desk = await readVerdictJson<Record<string, unknown>>("verdict/desk.json");
    if (!desk) return NextResponse.json({ ok: false, error: "desk snapshot is not published yet" }, { status: 404 });
    return NextResponse.json(desk);
  } catch (err) {
    return NextResponse.json({ ok: false, error: String(err) }, { status: 500 });
  }
}
