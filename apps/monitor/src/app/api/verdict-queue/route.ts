import { NextResponse } from "next/server";
import { readVerdictMarks, readVerdictQueue } from "@/lib/verdictCloud";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  try {
    const [queue, marks] = await Promise.all([readVerdictQueue(), readVerdictMarks()]);
    const saved = Object.values(marks);
    const judged = new Set(saved.map((row) => row.id));
    const items = queue.filter((row) => !judged.has(row.id));
    return NextResponse.json({
      cloud: true,
      items,
      saved,
      remaining: items.length,
      labeled: saved.length,
    });
  } catch (err) {
    return NextResponse.json({ error: String(err) }, { status: 500 });
  }
}
