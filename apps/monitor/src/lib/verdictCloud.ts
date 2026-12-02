import { createHash, createSign } from "crypto";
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

const FRESH_OBJECTS = new Set(["verdict/index.json", "verdict/triage.json"]);

async function gcsGet(object: string): Promise<Buffer | null> {
  if (!object || object.includes("..") || !object.startsWith("verdict/")) return null;
  // The queue index changes every page upload. A Cloud Run instance was keeping
  // the first copy forever, so the site stayed on a page whose stretches were
  // already Done.
  if (!FRESH_OBJECTS.has(object)) {
    const hit = objectCache.get(object);
    if (hit) return hit;
  }
  if (!auth) auth = new GoogleAuth({ scopes: ["https://www.googleapis.com/auth/devstorage.read_only"] });
  const client = await auth.getClient();
  const token = await client.getAccessToken();
  if (!token.token) throw new Error("verdict gcs auth");
  const url = `https://storage.googleapis.com/storage/v1/b/${encodeURIComponent(BUCKET)}/o/${encodeURIComponent(object)}?alt=media`;
  const res = await fetch(url, { headers: { Authorization: `Bearer ${token.token}` } });
  if (res.status === 404) return null;
  if (!res.ok) throw new Error(`verdict gcs ${res.status}`);
  const buf = Buffer.from(await res.arrayBuffer());
  if (!FRESH_OBJECTS.has(object) && buf.length < 2_000_000) objectCache.set(object, buf);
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

const STILL_URL_TTL_S = 6 * 60 * 60;
const STILL_SIGN_SLOT_MS = 30 * 60 * 1000;
const signedUrlCache = new Map<string, string>();
type StillSigner = { email: string; sign: (payload: string) => Promise<Buffer> };
let signerPromise: Promise<StillSigner> | null = null;

function encodeRfc3986(value: string): string {
  return encodeURIComponent(value).replace(/[!'()*]/g, (ch) => `%${ch.charCodeAt(0).toString(16).toUpperCase()}`);
}

function signingStamp(now = Date.now()): { date: string; datestamp: string } {
  const slot = Math.floor(now / STILL_SIGN_SLOT_MS) * STILL_SIGN_SLOT_MS;
  const d = new Date(slot);
  const y = d.getUTCFullYear();
  const m = String(d.getUTCMonth() + 1).padStart(2, "0");
  const day = String(d.getUTCDate()).padStart(2, "0");
  const hh = String(d.getUTCHours()).padStart(2, "0");
  const mm = String(d.getUTCMinutes()).padStart(2, "0");
  const datestamp = `${y}${m}${day}`;
  return { date: `${datestamp}T${hh}${mm}00Z`, datestamp };
}

async function runtimeSignerEmail(): Promise<string> {
  if (process.env.VERDICT_SIGNER_EMAIL) return process.env.VERDICT_SIGNER_EMAIL;
  const res = await fetch(
    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/email",
    { headers: { "Metadata-Flavor": "Google" } },
  );
  if (!res.ok) throw new Error("verdict signer email missing");
  return (await res.text()).trim();
}

function getSigner(): Promise<StillSigner> {
  if (!signerPromise) {
    signerPromise = loadSigner().catch((err) => {
      signerPromise = null;
      throw err;
    });
  }
  return signerPromise;
}

async function loadSigner(): Promise<StillSigner> {
  const signerAuth = new GoogleAuth({ scopes: ["https://www.googleapis.com/auth/cloud-platform"] });
  const client = await signerAuth.getClient();
  let email = "";
  let privateKey = "";
  try {
    const creds = (await signerAuth.getCredentials()) as { client_email?: string; private_key?: string };
    email = creds.client_email || "";
    privateKey = creds.private_key || "";
  } catch {
    email = "";
  }
  if (!email) email = await runtimeSignerEmail();
  if (privateKey) {
    const key = privateKey;
    return {
      email,
      sign: async (payload) => createSign("RSA-SHA256").update(payload).sign(key),
    };
  }
  return {
    email,
    sign: async (payload) => {
      const url = `https://iamcredentials.googleapis.com/v1/projects/-/serviceAccounts/${encodeURIComponent(email)}:signBlob`;
      const res = await client.request<{ signedBlob?: string }>({
        url,
        method: "POST",
        data: { payload: Buffer.from(payload).toString("base64") },
      });
      const signed = res.data?.signedBlob;
      if (!signed) throw new Error("verdict signBlob empty");
      return Buffer.from(signed, "base64");
    },
  };
}

export async function signedReadUrl(object: string): Promise<string> {
  if (!object || object.includes("..") || !object.startsWith("verdict/")) throw new Error("bad object");
  const stamp = signingStamp();
  const cacheKey = `${stamp.date}:${object}`;
  const hit = signedUrlCache.get(cacheKey);
  if (hit) return hit;
  const signer = await getSigner();
  const credential = `${signer.email}/${stamp.datestamp}/auto/storage/goog4_request`;
  const pairs = [
    ["X-Goog-Algorithm", "GOOG4-RSA-SHA256"],
    ["X-Goog-Credential", credential],
    ["X-Goog-Date", stamp.date],
    ["X-Goog-Expires", String(STILL_URL_TTL_S)],
    ["X-Goog-SignedHeaders", "host"],
  ].sort((a, b) => (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0));
  const canonicalQuery = pairs.map(([k, v]) => `${encodeRfc3986(k)}=${encodeRfc3986(v)}`).join("&");
  const path = `/${BUCKET}/${object.split("/").map(encodeRfc3986).join("/")}`;
  const canonical = ["GET", path, canonicalQuery, "host:storage.googleapis.com\n", "host", "UNSIGNED-PAYLOAD"].join("\n");
  const hash = createHash("sha256").update(canonical).digest("hex");
  const stringToSign = ["GOOG4-RSA-SHA256", stamp.date, `${stamp.datestamp}/auto/storage/goog4_request`, hash].join("\n");
  const signature = (await signer.sign(stringToSign)).toString("hex");
  const url = `https://storage.googleapis.com${path}?${canonicalQuery}&X-Goog-Signature=${signature}`;
  signedUrlCache.set(cacheKey, url);
  if (signedUrlCache.size > 4000) {
    for (const key of signedUrlCache.keys()) {
      if (!key.startsWith(stamp.date)) signedUrlCache.delete(key);
    }
  }
  return url;
}

function stillObject(stillUrl: string, session: string): string | null {
  if (!stillUrl || /^https?:\/\//i.test(stillUrl)) return null;
  const q = stillUrl.indexOf("?");
  const params = new URLSearchParams(q >= 0 ? stillUrl.slice(q + 1) : "");
  const file = params.get("file") || "";
  const sess = params.get("session") || session;
  if (
    !file ||
    !sess ||
    file.includes("..") ||
    sess.includes("..") ||
    file.includes("/") ||
    file.includes("\\") ||
    sess.includes("/") ||
    sess.includes("\\")
  ) {
    return null;
  }
  return `verdict/stills/${sess}/${file}`;
}

async function attachSignedStills(sessions: Array<Record<string, unknown>>) {
  const frames: Array<Record<string, unknown>> = [];
  const objects: string[] = [];
  for (const sessionRow of sessions) {
    const session = String(sessionRow.session || "");
    for (const episode of (sessionRow.episodes as Array<Record<string, unknown>>) || []) {
      if (!episode.in_chunk) continue;
      for (const frame of (episode.frames as Array<Record<string, unknown>>) || []) {
        const object = stillObject(String(frame.still_url || ""), session);
        if (!object) continue;
        frames.push(frame);
        objects.push(object);
      }
    }
  }
  if (!objects.length) return;
  let signingOff = false;
  let cursor = 0;
  const worker = async () => {
    while (cursor < objects.length && !signingOff) {
      const index = cursor++;
      try {
        frames[index].still_url = await signedReadUrl(objects[index]);
      } catch (err) {
        signingOff = true;
        console.error("verdict still sign failed", err);
      }
    }
  };
  await Promise.all(Array.from({ length: Math.min(20, objects.length) }, () => worker()));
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
    for (const entry of index.chunks) {
      if (!(entry.ids || []).some((id) => !done[id])) continue;
      const loaded = await readVerdictJson<Record<string, unknown>>(entry.object);
      const ids = ((loaded?.chunk as { ready?: string[] } | undefined)?.ready || []).filter((id) => !done[id]);
      if (!loaded || !ids.length) continue;
      triage = loaded;
      break;
    }
  } else {
    triage = await readVerdictJson<Record<string, unknown>>("verdict/triage.json");
  }
  if (!triage) {
    return {
      sessions: [],
      human_frames: {},
      human_done: done,
      chunk: {
        ready: [],
        in_chunk: 0,
        pending_total: Math.max(0, pendingFromIndex - Object.keys(done).length),
        done_total: Object.keys(done).length,
      },
    };
  }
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
  await attachSignedStills(sessions);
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
