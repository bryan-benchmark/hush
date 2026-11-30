import { NextResponse } from "next/server";
import { adminDb } from "@/lib/firebaseAdmin";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET() {
  try {
    const snap = await adminDb().collection("lab_board").doc("current").get();
    if (!snap.exists) {
      return NextResponse.json(
        { ok: false, error: "lab_board/current is empty" },
        { status: 404 },
      );
    }
    return NextResponse.json({
      ok: true,
      utc: new Date().toISOString(),
      board: snap.data(),
    });
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    return NextResponse.json({ ok: false, error: message }, { status: 500 });
  }
}
