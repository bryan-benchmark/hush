import { appendFileSync, existsSync, mkdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { NextResponse } from "next/server";
import { FieldValue } from "firebase-admin/firestore";
import { waitlistDb } from "@/lib/firebaseAdmin";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

export async function POST(request: Request) {
  let body: { email?: unknown };
  try {
    body = await request.json();
  } catch {
    return NextResponse.json({ ok: false }, { status: 400 });
  }
  const email = typeof body.email === "string" ? body.email.trim().toLowerCase() : "";
  if (!EMAIL.test(email) || email.length > 200 || email.includes("/")) {
    return NextResponse.json({ ok: false }, { status: 400 });
  }
  let saved = false;
  try {
    const ref = waitlistDb().collection("waitlist").doc(email);
    const existing = await ref.get();
    if (!existing.exists) {
      await ref.set({
        email,
        source: "landing",
        createdAt: FieldValue.serverTimestamp(),
      });
    }
    saved = true;
  } catch (err) {
    console.error("waitlist", err instanceof Error ? err.message : err);
  }
  if (rememberLocal(email)) saved = true;
  if (!saved) return NextResponse.json({ ok: false }, { status: 500 });
  return NextResponse.json({ ok: true });
}

function rememberLocal(email: string): boolean {
  const root = process.env.OHUSH_DATA || "C:\\OHushData";
  if (!existsSync(root)) return false;
  const file = path.join(root, "indexes", "waitlist.jsonl");
  try {
    mkdirSync(path.dirname(file), { recursive: true });
    const prior = existsSync(file) ? readFileSync(file, "utf8") : "";
    if (!prior.includes(`"email":"${email}"`)) {
      appendFileSync(file, `${JSON.stringify({ email, source: "landing", at: new Date().toISOString() })}\n`);
    }
    return true;
  } catch (err) {
    console.error("waitlist file", err instanceof Error ? err.message : err);
    return false;
  }
}
