import { appendFileSync, existsSync, mkdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { NextResponse } from "next/server";
import { FieldValue } from "firebase-admin/firestore";
import { waitlistDb } from "@/lib/firebaseAdmin";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

const RESEARCH_KEYS = ["watch", "setup", "during", "rather", "prototype"] as const;

type Research = Partial<Record<(typeof RESEARCH_KEYS)[number], string>>;

export async function POST(request: Request) {
  let body: { email?: unknown; research?: unknown };
  try {
    body = await request.json();
  } catch {
    return NextResponse.json({ ok: false }, { status: 400 });
  }
  const email = typeof body.email === "string" ? body.email.trim().toLowerCase() : "";
  if (!EMAIL.test(email) || email.length > 200 || email.includes("/")) {
    return NextResponse.json({ ok: false }, { status: 400 });
  }
  const research = cleanResearch(body.research);
  let saved = false;
  let duplicate = false;
  try {
    const ref = waitlistDb().collection("waitlist").doc(email);
    const existing = await ref.get();
    duplicate = existing.exists;
    if (!existing.exists) {
      await ref.set({
        email,
        source: "landing",
        createdAt: FieldValue.serverTimestamp(),
        ...(research ? { research, researchAt: FieldValue.serverTimestamp() } : {}),
      });
    } else if (research) {
      await ref.set(
        { research, researchAt: FieldValue.serverTimestamp() },
        { merge: true },
      );
    }
    saved = true;
  } catch (err) {
    console.error("waitlist", err instanceof Error ? err.message : err);
  }
  if (rememberLocal(email, research)) saved = true;
  if (!saved) return NextResponse.json({ ok: false }, { status: 500 });
  return NextResponse.json({ ok: true, duplicate });
}

function cleanResearch(value: unknown): Research | null {
  if (!value || typeof value !== "object") return null;
  const source = value as Record<string, unknown>;
  const research: Research = {};
  for (const key of RESEARCH_KEYS) {
    const raw = source[key];
    if (typeof raw !== "string") continue;
    const text = raw.replace(/[\u0000-\u001f]/g, "").trim().slice(0, 160);
    if (text) research[key] = text;
  }
  return Object.keys(research).length ? research : null;
}

function rememberLocal(email: string, research: Research | null): boolean {
  const root = process.env.OHUSH_DATA || "C:\\OHushData";
  if (!existsSync(root)) return false;
  const file = path.join(root, "indexes", "waitlist.jsonl");
  try {
    mkdirSync(path.dirname(file), { recursive: true });
    const prior = existsSync(file) ? readFileSync(file, "utf8") : "";
    const row = JSON.stringify({
      email,
      source: "landing",
      at: new Date().toISOString(),
      ...(research ? { research } : {}),
    });
    if (!research && prior.includes(`"email":"${email}"`)) return true;
    appendFileSync(file, `${row}\n`);
    return true;
  } catch (err) {
    console.error("waitlist file", err instanceof Error ? err.message : err);
    return false;
  }
}
