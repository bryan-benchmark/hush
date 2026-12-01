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

const jsonCache = new Map<string, { at: number; value: unknown }>();

export function verdictSafeId(episode: string): string {
  return episode.replace(/[^A-Za-z0-9._-]+/g, "_").replace(/^_+|_+$/g, "").slice(0, 180);
}

export function verdictKey(session: string, t0: number, t1: number): string {
  return `${session}|${Number(t0).toFixed(3)}|${Number(t1).toFixed(3)}`;
}

export async function readVerdictJson<T>(object: string): Promise<T | null> {
  const hit = jsonCache.get(object);
  if (hit && Date.now() - hit.at < 15_000) return hit.value as T;
  const buf = await gcsGet(object);
  if (!buf) return null;
  const value = JSON.parse(buf.toString("utf8")) as T;
  jsonCache.set(object, { at: Date.now(), value });
  return value;
}

export async function verdictStill(session: string, file: string): Promise<Buffer | null> {
  if (!session || !file || session.includes("..") || file.includes("..") || file.includes("/") || file.includes("\\")) {
    return null;
  }
  return gcsGet(`verdict/stills/${session}/${file}`);
}

export async function verdictStretchAudio(session: string, t0: number, t1: number): Promise<Buffer | null> {
  if (!session || session.includes("..") || session.includes("/") || session.includes("\\")) return null;
  return gcsGet(`verdict/audio/${verdictSafeId(verdictKey(session, t0, t1))}.wav`);
}

type MarkRow = { t: string; mark: string };
type CutRow = { key: string; cut_t: number; t0: number; t1: number };
type DoneRow = { key: string; session: string; t0: number; t1: number; utc: string };

function asMarks(rows: MarkRow[] | undefined): Record<string, string> {
  const out: Record<string, string> = {};
  for (const row of rows || []) {
    if (MARKS.has(row.mark)) out[String(Number(row.t))] = row.mark;
  }
  return out;
}

async function readDoneMap(): Promise<Record<string, DoneRow>> {
  const snap = await adminDb().collection("verdict_done").get();
  const out: Record<string, DoneRow> = {};
  for (const doc of snap.docs) {
    const row = doc.data() as DoneRow;
    if (row?.key) out[row.key] = row;
  }
  return out;
}

export async function readVerdictTriage(): Promise<Record<string, unknown> | null> {
  const done = await readDoneMap();
  const index = await readVerdictJson<{ pending_total?: number; chunks?: { object: string; ids?: string[] }[] }>(
    "verdict/index.json",
  );
  let triage: Record<string, unknown> | null = null;
  let pendingFromIndex = 0;
  if (index?.chunks?.length) {
    pendingFromIndex = Number(index.pending_total || 0);
    const open = index.chunks.find((chunk) => (chunk.ids || []).some((id) => !done[id]));
    if (open?.object) triage = await readVerdictJson<Record<string, unknown>>(open.object);
  }
  if (!triage) triage = await readVerdictJson<Record<string, unknown>>("verdict/triage.json");
  if (!triage) return null;
  const frameSnap = await adminDb().collection("verdict_frames").get();
  const bySession: Record<string, Record<string, string>> = {};
  for (const doc of frameSnap.docs) {
    bySession[doc.id] = asMarks((doc.data().marks || []) as MarkRow[]);
  }
  const ready = ((triage.chunk as { ready?: string[] } | undefined)?.ready || []).filter((id) => !done[id]);
  const next = new Set(ready.slice(0, 16));
  const human = { ...((triage.human_frames as Record<string, Record<string, string>>) || {}) };
  const sessions = (triage.sessions as Array<Record<string, unknown>>) || [];
  for (const sessionRow of sessions) {
    const session = String(sessionRow.session || "");
    const overlay = { ...(human[session] || {}), ...(bySession[session] || {}) };
    human[session] = overlay;
    for (const episode of (sessionRow.episodes as Array<Record<string, unknown>>) || []) {
      const id = verdictKey(session, Number(episode.t0), Number(episode.t1));
      const finished = Boolean(done[id]);
      episode.in_chunk = next.has(id);
      episode.human_done = done[id] || null;
      episode.already_cleared = finished;
      const frames = (episode.frames as Array<Record<string, unknown>>) || [];
      if (!episode.in_chunk) episode.frames = [];
      else {
        for (const frame of frames) {
          const t = Number(frame.t);
          const key = Object.keys(overlay).find((k) => Math.abs(Number(k) - t) < 1e-6);
          frame.human = key ? overlay[key] : null;
        }
      }
    }
  }
  const chunk = { ...((triage.chunk as Record<string, unknown>) || {}) };
  const publishedPending = Math.max(pendingFromIndex, Number(chunk.pending_total || ready.length));
  chunk.in_chunk = next.size;
  chunk.pending_total = Math.max(0, publishedPending - Object.keys(done).length);
  chunk.done_total = Number(chunk.done_total || 0) + Object.keys(done).length;
  return { ...triage, sessions, human_frames: human, human_done: done, chunk };
}

export async function saveVerdictFrames(body: {
  session?: string;
  marks?: Record<string, string>;
  clear_times?: number[];
  cut_t?: number;
  stretch_times?: number[];
  t0?: number;
  t1?: number;
  done?: boolean;
  clear_cut?: boolean;
}) {
  const session = String(body.session || "");
  if (!session || session.includes("..") || session.includes("/") || session.includes("\\")) {
    throw new Error("bad session");
  }
  const db = adminDb();
  const ref = db.collection("verdict_frames").doc(session);
  const snap = await ref.get();
  const data = snap.data() || {};
  const marks = asMarks((data.marks || []) as MarkRow[]);
  const cuts = [ ...((data.cuts || []) as CutRow[]) ];
  for (const t of body.clear_times || []) {
    for (const key of Object.keys(marks)) {
      if (Math.abs(Number(key) - Number(t)) < 1e-6) delete marks[key];
    }
  }
  for (const [k, v] of Object.entries(body.marks || {})) {
    if (!MARKS.has(v)) throw new Error("bad mark");
    const key = String(Number(k));
    for (const old of Object.keys(marks)) {
      if (Math.abs(Number(old) - Number(key)) < 1e-6) delete marks[old];
    }
    marks[key] = v;
  }
  if (body.cut_t != null && body.stretch_times) {
    const cut = Number(body.cut_t);
    for (const t of body.stretch_times) {
      const key = String(Number(t));
      marks[key] = Number(t) + 1e-9 >= cut ? "mute" : "keep";
    }
  }
  let cutRow: CutRow | null = null;
  if (body.t0 != null && body.t1 != null) {
    const key = verdictKey(session, Number(body.t0), Number(body.t1));
    const without = cuts.filter((row) => row.key !== key);
    if (body.clear_cut) {
      cuts.length = 0;
      cuts.push(...without);
    } else if (body.cut_t != null) {
      cutRow = { key, cut_t: Number(body.cut_t), t0: Number(body.t0), t1: Number(body.t1) };
      cuts.length = 0;
      cuts.push(...without, cutRow);
    }
    const doneRef = db.collection("verdict_done").doc(verdictSafeId(key));
    if (body.done === true) {
      await doneRef.set({
        key,
        session,
        t0: Number(body.t0),
        t1: Number(body.t1),
        utc: new Date().toISOString(),
      });
    } else if (body.done === false) {
      await doneRef.delete();
    }
  }
  await ref.set({
    marks: Object.entries(marks).map(([t, mark]) => ({ t, mark })),
    cuts,
  });
  const done = await readDoneMap();
  return { ok: true, session, marks, cut: cutRow, done_map: done };
}
