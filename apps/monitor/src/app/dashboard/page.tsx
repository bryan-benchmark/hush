"use client";

import { useEffect, useState } from "react";
import Link from "next/link";

type Pile = { prepared?: number; done?: number; waiting?: number };
type Board = {
  updated_utc?: string;
  day_et?: string;
  pile?: Pile;
  ticks_today?: number;
  backlog_sessions?: number;
  capacity_plain?: string;
  last_tick?: { utc?: string; mode?: string; sessions_n?: number; sessions?: string[] };
  live_job?: { phase?: string; session?: string; updated_utc?: string };
};

type Payload = { ok: boolean; utc?: string; error?: string; board?: Board };

function num(value: unknown): string {
  return typeof value === "number" ? value.toLocaleString("en-US") : "—";
}

export default function DashboardPage() {
  const [data, setData] = useState<Payload | null>(null);
  const [err, setErr] = useState("");

  useEffect(() => {
    let alive = true;
    async function load() {
      try {
        const res = await fetch("/api/lab-board", { cache: "no-store" });
        const json = (await res.json()) as Payload;
        if (!alive) return;
        if (!res.ok || !json.ok) {
          setErr(json.error || `HTTP ${res.status}`);
          return;
        }
        setErr("");
        setData(json);
      } catch (e) {
        if (!alive) return;
        setErr(e instanceof Error ? e.message : String(e));
      }
    }
    load();
    const id = window.setInterval(load, 30000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, []);

  const board = data?.board;
  const pile = board?.pile || {};
  const job = board?.live_job || {};

  return (
    <main
      style={{
        minHeight: "100vh",
        padding: "2rem clamp(1rem, 4vw, 3rem)",
        background: "linear-gradient(160deg, #0b1220 0%, #152238 45%, #1a1a14 100%)",
        color: "#f1f3f5",
        fontFamily: '"IBM Plex Sans", "Segoe UI", sans-serif',
      }}
    >
      <header style={{ marginBottom: "2rem", maxWidth: 720 }}>
        <p style={{ letterSpacing: "0.18em", textTransform: "uppercase", opacity: 0.7, fontSize: 12 }}>
          Label board
        </p>
        <h1 style={{ fontFamily: '"IBM Plex Serif", Georgia, serif', fontSize: "clamp(2rem, 4vw, 3rem)", margin: "0.2em 0" }}>
          Tapes
        </h1>
        <p style={{ opacity: 0.8 }}>
          Written by the lab into Firestore. This page and the machine read the same record.
        </p>
        <p style={{ fontSize: 13, opacity: 0.55 }}>
          {board?.updated_utc ? `Lab wrote ${board.updated_utc}` : err || "Loading…"}
        </p>
      </header>

      {err ? <p style={{ color: "#ffc9c9" }}>{err}</p> : null}

      <section style={{ display: "flex", gap: "1rem", flexWrap: "wrap", marginBottom: "2rem" }}>
        {[
          ["Done", num(pile.done)],
          ["Waiting", num(pile.waiting)],
          ["Pile", num(pile.prepared)],
        ].map(([label, value]) => (
          <article
            key={label}
            style={{
              minWidth: 160,
              padding: "1rem 1.25rem",
              borderRadius: 12,
              background: "rgba(255,255,255,0.06)",
            }}
          >
            <p style={{ margin: 0, opacity: 0.65, fontSize: 13 }}>{label}</p>
            <p style={{ margin: "0.2rem 0 0", fontSize: 40, fontVariantNumeric: "tabular-nums" }}>{value}</p>
          </article>
        ))}
      </section>

      <section style={{ maxWidth: 720, opacity: 0.9, lineHeight: 1.5 }}>
        {board?.capacity_plain ? <p>{board.capacity_plain}</p> : null}
        {job.phase ? (
          <p>
            Labeling {job.session || "a tape"} · {job.phase}
            {job.updated_utc ? ` · ${job.updated_utc}` : ""}
          </p>
        ) : (
          <p>No tape is being labeled right now.</p>
        )}
        {board?.last_tick?.utc ? (
          <p style={{ opacity: 0.7, fontSize: 14 }}>
            Last tick {board.last_tick.utc}
            {board.last_tick.sessions_n != null ? ` · ${board.last_tick.sessions_n} tapes` : ""}
          </p>
        ) : null}
        <p>
          <Link href="/verdict" style={{ color: "#ffd8a8" }}>
            Verdict
          </Link>
        </p>
      </section>
    </main>
  );
}
