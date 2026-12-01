import { NextRequest, NextResponse } from "next/server";
import { verdictFrame } from "@/lib/verdictCloud";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export async function GET(req: NextRequest) {
  const id = req.nextUrl.searchParams.get("id") || "";
  const index = req.nextUrl.searchParams.get("i") || "0";
  if (!id) return NextResponse.json({ error: "id required" }, { status: 400 });
  try {
    const buf = await verdictFrame(id, index);
    if (!buf) return NextResponse.json({ error: "missing" }, { status: 404 });
    return new NextResponse(new Uint8Array(buf), {
      status: 200,
      headers: { "Content-Type": "image/jpeg", "Cache-Control": "private, max-age=3600" },
    });
  } catch (err) {
    return NextResponse.json({ error: String(err) }, { status: 500 });
  }
}
