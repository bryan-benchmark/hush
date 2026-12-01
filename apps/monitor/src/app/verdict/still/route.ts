import { NextRequest, NextResponse } from "next/server";
import { verdictStill } from "@/lib/verdictCloud";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(req: NextRequest) {
  const session = req.nextUrl.searchParams.get("session") || "";
  const file = req.nextUrl.searchParams.get("file") || "";
  try {
    const buf = await verdictStill(session, file);
    if (!buf) return new NextResponse("missing", { status: 404 });
    return new NextResponse(new Uint8Array(buf), {
      headers: { "Content-Type": "image/jpeg", "Cache-Control": "private, max-age=3600" },
    });
  } catch (err) {
    return NextResponse.json({ error: String(err) }, { status: 500 });
  }
}
