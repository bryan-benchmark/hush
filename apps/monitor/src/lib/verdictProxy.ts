import { NextRequest, NextResponse } from "next/server";
import { verdictOrigin } from "@/lib/verdictOrigin";

const HOP = new Set([
  "host",
  "connection",
  "content-length",
  "transfer-encoding",
  "keep-alive",
  "proxy-authenticate",
  "proxy-authorization",
  "te",
  "trailers",
  "upgrade",
  "cookie",
  "accept-encoding",
]);

/** Schedule and overnight still read the lab viewer. The verdict page itself does not. */
export async function proxyVerdict(req: NextRequest, parts: string[]): Promise<NextResponse> {
  const base = verdictOrigin();
  const url = `${base}/${parts.join("/")}${req.nextUrl.search}`;
  const headers = new Headers();
  req.headers.forEach((value, key) => {
    if (!HOP.has(key.toLowerCase())) headers.set(key, value);
  });
  try {
    const upstream = await fetch(url, {
      method: req.method,
      headers,
      redirect: "manual",
      cache: "no-store",
    });
    const out = new Headers();
    upstream.headers.forEach((value, key) => {
      const k = key.toLowerCase();
      if (!HOP.has(k) && k !== "content-encoding") out.set(key, value);
    });
    out.set("Cache-Control", "no-store");
    return new NextResponse(upstream.body, { status: upstream.status, headers: out });
  } catch (err) {
    const msg = err instanceof Error ? err.message : String(err);
    return NextResponse.json({ ok: false, error: msg, origin: base }, { status: 502 });
  }
}
