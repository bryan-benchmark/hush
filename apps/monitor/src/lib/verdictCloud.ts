import { GoogleAuth } from "google-auth-library";
import { adminDb } from "@/lib/firebaseAdmin";

const BUCKET = process.env.FARM_BUCKET || process.env.CROWD_BUCKET || "hushdev-748439071367-crowd";
const QUEUE_OBJECT = "verdict/queue.json";

export type VerdictFrame = { t_s: number; object: string };
export type VerdictClip = {
  id: string;
  session: string;
  t0: number;
  t1: number;
  channel?: string;
  why?: string;
  caption?: string;
  duration_s: number;
  audio_object: string;
  frames: VerdictFrame[];
};

export type VerdictMark = {
  id: string;
  session: string;
  t0: number;
  t1: number;
  mark: "keep" | "mute" | "drop";
  note: string;
  by: string;
  saved_at: string;
};

const MARKS = new Set(["keep", "mute", "drop"]);

let auth: GoogleAuth | null = null;
const objectCache = new Map<string, Buffer>();
let queueCache: { at: number; clips: VerdictClip[] } | null = null;

async function gcsGet(object: string): Promise<Buffer | null> {
  if (!object || object.includes("..") || !object.startsWith("verdict/")) return null;
  const hit = objectCache.get(object);
  if (hit) return hit;
  if (!auth) auth = new GoogleAuth({ scopes: ["https://www.googleapis.com/auth/devstorage.read_only"] });
  const client = await auth.getClient();
  const token = await client.getAccessToken();
  if (!token.token) throw new Error("verdict gcs auth");
  const url = `https://storage.googleapis.com/storage/v1/b/${encodeURIComponent(BUCKET)}/o/${encodeURIComponent(object)}?alt=media`;
  const res = await fetch(url, { headers: { Authorization: `Bearer ${token.token}` } });
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(`verdict gcs ${res.status}`);
  const buf = Buffer.from(await res.arrayBuffer());
  if (buf.length < 2_000_000) objectCache.set(object, buf);
  return buf;
}

export async function readVerdictQueue(): Promise<VerdictClip[]> {
  if (queueCache && Date.now() - queueCache.at < 15_000) return queueCache.clips;
  const buf = await gcsGet(QUEUE_OBJECT);
  if (!buf) {
    queueCache = { at: Date.now(), clips: [] };
    return [];
  }
  const parsed = JSON.parse(buf.toString("utf8")) as { items?: VerdictClip[] };
  const clips = Array.isArray(parsed.items) ? parsed.items : [];
  queueCache = { at: Date.now(), clips };
  return clips;
}

export async function verdictAudio(id: string): Promise<Buffer | null> {
  const clip = (await readVerdictQueue()).find((row) => row.id === id);
  if (!clip?.audio_object) return null;
  return gcsGet(clip.audio_object);
}

export async function verdictFrame(id: string, index: string): Promise<Buffer | null> {
  const clip = (await readVerdictQueue()).find((row) => row.id === id);
  if (!clip) return null;
  const frame = /^\d+$/.test(index) ? clip.frames[Number(index)] : clip.frames.find((row) => row.object.endsWith(index));
  if (!frame?.object.startsWith("verdict/clips/")) return null;
  return gcsGet(frame.object);
}

export async function readVerdictMarks(): Promise<Record<string, VerdictMark>> {
  const snap = await adminDb().collection("verdict_marks").get();
  const out: Record<string, VerdictMark> = {};
  for (const doc of snap.docs) {
    const data = doc.data() as VerdictMark;
    if (data?.id && MARKS.has(data.mark)) out[doc.id] = data;
  }
  return out;
}

export async function writeVerdictMark(row: VerdictMark) {
  if (!MARKS.has(row.mark)) throw new Error("bad mark");
  await adminDb().collection("verdict_marks").doc(row.id).set(row, { merge: true });
}
