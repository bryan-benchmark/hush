"use client";

import { useEffect, useState } from "react";

type FleetPayload = {
  ok: boolean;
  utc?: string;
  error?: string;
  machines?: Array<Record<string, unknown>>;
  heartbeats?: Array<Record<string, unknown>>;
  alerts?: Array<Record<string, unknown>>;
  schedule?: Record<string, unknown> | null;
};

function healthColor(h: unknown): string {
  const v = String(h || "unknown").toLowerCase();
  if (v === "green") return "#2f9e44";
  if (v === "yellow") return "#f59f00";
  if (v === "red") return "#e03131";
  return "#868e96";
}

export default function FleetPage() {
  const [data, setData] = useState<FleetPayload | null>(null);
  const [err, setErr] = useState("");

  useEffect(() => {
    let alive = true;
    async function load() {
      try {
        const res = await fetch("/api/fleet", { cache: "no-store" });
        const json = (await res.json()) as FleetPayload;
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
    const id = window.setInterval(load, 15000);
    return () => {
      alive = false;
      window.clearInterval(id);
    };
  }, []);

  const heartbeats = data?.heartbeats || [];
  const alerts = data?.alerts || [];

  return (
    <main
      style={{
        minHeight: "100vh",
        padding: "2rem clamp(1rem, 4vw, 3rem)",
        background: "linear-gradient(160deg, #0b1220 0%, #152238 45%, #1a1a14 100%)",
        color: "#f1f3f5",
        fontFamily: '"IBM Plex Sans", "Segoe UI", sans-serif",
      }}
    >
      <header style={{ marginBottom: "2rem", maxWidth: 1100 }}>
        <p style={{ letterSpacing: "0.18em", textTransform: "uppercase", opacity: 0.7, fontSize: 12 }}>
          Hush Fleet
        </p>
        <h1 style={{ fontFamily: '"IBM Plex Serif", Georgia, serif', fontSize: "clamp(2rem, 4vw, 3rem)", margin: "0.2em 0" }}>
          Lab control
        </h1>
        <p style={{ opacity: 0.8, maxWidth: 42 * 16 }}>
          24/7 view of every Hush machine — heartbeats, streams, overnight label window, open alerts.
          Refreshes every 15s from Firestore.
        </p>
        <p style={{ fontSize: 13, opacity: 0.55 }}>{data?.utc ? `Fetched ${data.utc}` : err || "Loading…"}</p>
      </header>

      {err ? (
        <p style={{ color: "#ffa8a8" }}>{err}</p>
      ) : (
        <>
          <section
            style={{
              display: "grid",
              gridTemplateColumns: "repeat(auto-fill, minmax(260px, 1fr))",
              gap: "1rem",
              marginBottom: "2rem",
            }}
          >
            {heartbeats.map((hb) => {
              const mid = String(hb.machine_id || hb.id || "?");
              const health = hb.health || "unknown";
              const mode = (hb.node_mode as Record<string, unknown> | undefined) || {};
              const util = (hb.host_util as Record<string, unknown> | undefined) || {};
              const streams = Array.isArray(hb.streams) ? hb.streams : [];
              const age = typeof hb.age_s === "number" ? Math.round(hb.age_s) : null;
              return (
                <article
                  key={mid}
                  style={{
                    border: `1px solid ${healthColor(health)}55`,
                    background: "#0f1726cc",
                    padding: "1rem 1.1rem",
                    borderRadius: 4,
                  }}
                >
                  <div style={{ display: "flex", justifyContent: "space-between", gap: 8 }}>
                    <strong>{String(hb.display_name || mid)}</strong>
                    <span style={{ color: healthColor(health), fontWeight: 700 }}>{String(health)}</span>
                  </div>
                  <p style={{ fontSize: 13, opacity: 0.75, margin: "0.4rem 0" }}>
                    {mid} · age {age == null ? "?" : `${age}s`} · mode {String(mode.mode || "—")}
                  </p>
                  <p style={{ fontSize: 13, opacity: 0.75, margin: "0.2rem 0 0.8rem" }}>
                    CPU {String(util.cpu_pct ?? "—")}% · RAM{" "}
                    {String((util.memory as Record<string, unknown> | undefined)?.avail_gb ?? util.ram_avail_gb ?? "—")}{" "}
                    GB free · GPU {String((util.gpu as Record<string, unknown> | undefined)?.util_pct ?? "—")}%
                  </p>
                  <ul style={{ listStyle: "none", padding: 0, margin: 0, fontSize: 13 }}>
                    {streams.slice(0, 6).map((s, i) => {
                      const row = s as Record<string, unknown>;
                      if (!row.enabled) return null;
                      return (
                        <li key={String(row.instance_id || i)} style={{ opacity: 0.9, padding: "0.15rem 0" }}>
                          {String(row.instance_id)} — {row.locked ? "REC" : "idle"}{" "}
                          {row.channel_id ? `· ${String(row.channel_id)}` : ""}
                        </li>
                      );
                    })}
                  </ul>
                </article>
              );
            })}
            {!heartbeats.length && !err ? <p style={{ opacity: 0.6 }}>No heartbeats yet.</p> : null}
          </section>

          <section style={{ maxWidth: 1100 }}>
            <h2 style={{ fontSize: "1.1rem", letterSpacing: "0.06em", textTransform: "uppercase", opacity: 0.75 }}>
              Open alerts
            </h2>
            {!alerts.length ? (
              <p style={{ opacity: 0.6 }}>None open.</p>
            ) : (
              <ul style={{ paddingLeft: "1.1rem" }}>
                {alerts.map((a) => (
                  <li key={String(a.id)} style={{ marginBottom: "0.4rem" }}>
                    <strong>{String(a.machine_id)}</strong> {String(a.kind)} — {String(a.detail || "")}{" "}
                    {a.escalate ? <em>(escalate)</em> : null} · retries {String(a.retries ?? 0)}
                  </li>
                ))}
              </ul>
            )}
          </section>
        </>
      )}
    </main>
  );
}
