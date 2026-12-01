import { NextRequest, NextResponse } from "next/server";
import { readVerdictQueue, writeVerdictMark, type VerdictMark } from "@/lib/verdictCloud";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const MARKS = new Set(["keep", "mute", "drop"]);

export async function POST(req: NextRequest) {
  const body = (await req.json()) as { id?: string; mark?: string; by?: string; note?: string };
  const id = String(body.id || "");
  const mark = String(body.mark || "");
  const by = String(body.by || "").trim().slice(0, 40);
  const note = String(body.note || "").trim().slice(0, 400);
  if (!id || !MARKS.has(mark)) {
    return NextResponse.json({ error: "id and mark (keep, mute, or drop) are required" }, { status: 400 });
  }
  if (!by) return NextResponse.json({ error: "your name is required" }, { status: 400 });
  try {
    const clip = (await readVerdictQueue()).find((row) => row.id === id);
    if (!clip) return NextResponse.json({ error: "unknown clip" }, { status: 404 });
    const row: VerdictMark = {
      id,
      session: clip.session,
      t0: clip.t0,
      t1: clip.t1,
      mark: mark as VerdictMark["mark"],
      note,
      by,
      saved_at: new Date().toISOString(),
    };
    await writeVerdictMark(row);
    return NextResponse.json({ ok: true, id, by, mark });
  } catch (err) {
    return NextResponse.json({ error: String(err) }, { status: 500 });
  }
}
