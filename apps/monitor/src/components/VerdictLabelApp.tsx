"use client";

import { useEffect, useState } from "react";

type Frame = { t_s: number; object: string };
type Clip = {
  id: string;
  session: string;
  t0: number;
  t1: number;
  channel?: string;
  why?: string;
  caption?: string;
  duration_s: number;
  frames: Frame[];
};
type Saved = { id: string; mark: string; by: string; saved_at: string };

const CHOICES = [
  { id: "keep", title: "Keep", blurb: "This is the show. Leave the sound on." },
  { id: "mute", title: "Mute", blurb: "This is an ad or a break. The sound should go off." },
  { id: "drop", title: "Drop", blurb: "Guide, junk, or a bad picture. Do not train on it." },
] as const;

export function VerdictLabelApp() {
  const [items, setItems] = useState<Clip[]>([]);
  const [saved, setSaved] = useState<Saved[]>([]);
  const [index, setIndex] = useState(0);
  const [frame, setFrame] = useState(0);
  const [name, setName] = useState("");
  const [note, setNote] = useState("");
  const [error, setError] = useState("");
  const [saving, setSaving] = useState(false);

  useEffect(() => {
    setName(window.localStorage.getItem("ohush_verdict_name") || "");
    fetch("/api/verdict-queue")
      .then(async (res) => {
        const text = await res.text();
        try {
          return JSON.parse(text);
        } catch {
          throw new Error("Sign in with the farm password, then open Verdict again.");
        }
      })
      .then((data) => {
        if (data.error) {
          setError(String(data.error));
          return;
        }
        setItems((data.items ?? []) as Clip[]);
        setSaved((data.saved ?? []) as Saved[]);
      })
      .catch((err) => setError(String(err)));
  }, []);

  const clip = items[index];

  function remember(next: string) {
    setName(next);
    window.localStorage.setItem("ohush_verdict_name", next);
  }

  async function choose(mark: string) {
    if (!clip || saving) return;
    const who = name.trim();
    if (!who) {
      setError("Put your name in first, so the mark is yours.");
      return;
    }
    setSaving(true);
    setError("");
    try {
      const res = await fetch("/api/verdict-mark", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ id: clip.id, mark, by: who, note }),
      });
      const body = await res.json();
      if (!res.ok) throw new Error(body.error || "save failed");
      setSaved((prev) => [
        { id: clip.id, mark, by: who, saved_at: new Date().toISOString() },
        ...prev.filter((row) => row.id !== clip.id),
      ]);
      setItems((prev) => prev.filter((row) => row.id !== clip.id));
      setFrame(0);
      setNote("");
      setIndex(0);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setSaving(false);
    }
  }

  return (
    <main className="verdict-app">
      <style>{`
        .verdict-app { max-width: 720px; margin: 0 auto; padding: 16px 16px 96px; color: #14212b; font: 16px/1.4 system-ui, sans-serif; }
        .verdict-app h1 { font-size: 22px; margin: 0 0 4px; }
        .verdict-app .sub { color: #5a6b78; margin: 0 0 14px; }
        .verdict-app label { display: block; font-size: 13px; font-weight: 700; margin-bottom: 8px; }
        .verdict-app input, .verdict-app textarea { width: 100%; box-sizing: border-box; font: inherit; padding: 10px; border: 1px solid #c9d5de; border-radius: 8px; }
        .verdict-app img { width: 100%; background: #0e1620; border-radius: 10px; min-height: 180px; object-fit: contain; }
        .verdict-app audio { width: 100%; margin: 10px 0; }
        .verdict-app .row { display: flex; gap: 8px; align-items: center; margin: 8px 0; }
        .verdict-app .choices { display: grid; gap: 8px; }
        .verdict-app button { font: inherit; border: 0; border-radius: 10px; padding: 14px; text-align: left; cursor: pointer; }
        .verdict-app button.keep { background: #d9f5e5; }
        .verdict-app button.mute { background: #ffe1c2; }
        .verdict-app button.drop { background: #f3d7d7; }
        .verdict-app button.nav { background: #e8eef2; padding: 10px 14px; }
        .verdict-app .err { color: #9b2335; }
        .verdict-app .who { font-size: 13px; color: #5a6b78; }
      `}</style>
      <h1>Verdict</h1>
      <p className="sub">
        {items.length} left to label. {saved.length} already saved by the group.
      </p>
      <label>
        Your name
        <input value={name} onChange={(e) => remember(e.target.value)} placeholder="So the mark is yours" />
      </label>
      {error ? <p className="err">{error}</p> : null}
      {!clip ? (
        <p>Nothing is waiting. The lab uploads the next disagree stretches after each labeling pass.</p>
      ) : (
        <>
          <p>
            <b>{clip.channel || clip.session}</b>
            <br />
            <span className="who">
              {clip.t0.toFixed(1)}s–{clip.t1.toFixed(1)}s · {clip.duration_s.toFixed(0)}s of sound
              {clip.why ? ` · ${clip.why}` : ""}
            </span>
          </p>
          {clip.caption ? <p>{clip.caption}</p> : null}
          {clip.frames.length > 0 ? (
            <img
              key={`${clip.id}-${frame}`}
              alt={`Frame ${frame + 1} of ${clip.frames.length}`}
              src={`/api/verdict-frame?id=${encodeURIComponent(clip.id)}&i=${frame}`}
            />
          ) : (
            <p className="who">No frame was uploaded for this stretch. Use the sound.</p>
          )}
          {clip.frames.length > 1 ? (
            <div className="row">
              <button className="nav" type="button" onClick={() => setFrame((n) => Math.max(0, n - 1))}>
                Previous
              </button>
              <span>
                {frame + 1} / {clip.frames.length}
              </span>
              <button
                className="nav"
                type="button"
                onClick={() => setFrame((n) => Math.min(clip.frames.length - 1, n + 1))}
              >
                Next
              </button>
            </div>
          ) : null}
          <audio key={clip.id} controls preload="none" src={`/api/verdict-audio?id=${encodeURIComponent(clip.id)}`} />
          <label>
            Note
            <textarea value={note} onChange={(e) => setNote(e.target.value)} rows={2} />
          </label>
          <div className="choices">
            {CHOICES.map((choice) => (
              <button key={choice.id} className={choice.id} type="button" disabled={saving} onClick={() => choose(choice.id)}>
                <b>{choice.title}</b>
                <div className="who">{choice.blurb}</div>
              </button>
            ))}
          </div>
          {items.length > 1 ? (
            <div className="row">
              <button className="nav" type="button" onClick={() => { setIndex((n) => (n + 1) % items.length); setFrame(0); }}>
                Skip for now
              </button>
            </div>
          ) : null}
        </>
      )}
      {saved.length > 0 ? (
        <p className="who">
          Latest: {saved[0].by} marked {saved[0].mark}.
        </p>
      ) : null}
    </main>
  );
}
