import { NextRequest, NextResponse } from "next/server";
import { verdictStretchAudio } from "@/lib/verdictCloud";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(req: NextRequest) {
  const session = req.nextUrl.searchParams.get("session") || "";
  const t0 = Number(req.nextUrl.searchParams.get("t0") || "0");
  const t1 = Number(req.nextUrl.searchParams.get("t1") || "0");
  if (!session || !Number.isFinite(t0) || !Number.isFinite(t1) || Math.abs(t1 - t0) > 180) {
    return new NextResponse("bad request", { status: 400 });
  }
  try {
    const buf = await verdictStretchAudio(session, t0, t1);
    if (!buf) return new NextResponse("missing audio", { status: 404 });
    return new NextResponse(new Uint8Array(buf), {
      headers: { "Content-Type": "audio/wav", "Cache-Control": "private, max-age=3600" },
    });
  } catch (err) {
    return NextResponse.json({ error: String(err) }, { status: 500 });
  }
}
