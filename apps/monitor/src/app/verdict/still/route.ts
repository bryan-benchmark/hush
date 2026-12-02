import { NextRequest, NextResponse } from "next/server";
import { signedReadUrl, verdictStill } from "@/lib/verdictCloud";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

function safeNames(session: string, file: string): boolean {
  return Boolean(
    session &&
      file &&
      !session.includes("..") &&
      !file.includes("..") &&
      !session.includes("/") &&
      !session.includes("\\") &&
      !file.includes("/") &&
      !file.includes("\\"),
  );
}

export async function GET(req: NextRequest) {
  const session = req.nextUrl.searchParams.get("session") || "";
  const file = req.nextUrl.searchParams.get("file") || "";
  if (!safeNames(session, file)) return new NextResponse("missing", { status: 404 });
  try {
    const url = await signedReadUrl(`verdict/stills/${session}/${file}`);
    return NextResponse.redirect(url, 302);
  } catch {
    /* The hosting account cannot sign yet. Send the file through the site. */
  }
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
