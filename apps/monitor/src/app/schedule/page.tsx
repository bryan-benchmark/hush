"use client";

import { useEffect, useState } from "react";
import Link from "next/link";

type Row = {
  day?: string;
  time?: string;
  player_1?: string;
  player_2?: string;
  why?: string;
  length?: string;
  now?: boolean;
};

export default function SchedulePage() {
  const [rows, setRows] = useState<Row[]>([]);
  const [updated, setUpdated] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    fetch("/api/lab-schedule")
      .then(async (res) => {
        const text = await res.text();
        try {
          return JSON.parse(text);
        } catch {
          throw new Error("Sign in with the password, then open the schedule again.");
        }
      })
      .then((data) => {
        if (data.error && !data.rows) setError(String(data.error));
        setRows((data.rows || []) as Row[]);
        setUpdated(String(data.updated_utc || ""));
      })
      .catch((err) => setError(err instanceof Error ? err.message : String(err)));
  }, []);

  return (
    <main className="schedule-grid">
      <style>{`
        .schedule-grid { max-width: 960px; margin: 0 auto; padding: 20px 16px 48px; color: #14212b; background: #e8eef2; min-height: 100vh; font: 16px/1.4 "Segoe UI", sans-serif; }
        .schedule-grid h1 { font-size: 28px; margin: 0 0 6px; }
        .schedule-grid .sub { color: #5a6b78; margin: 0 0 16px; }
        .schedule-grid a { color: #14212b; font-weight: 700; }
        .schedule-grid table { width: 100%; border-collapse: collapse; background: #fff; }
        .schedule-grid th, .schedule-grid td { text-align: left; padding: 10px 12px; border-bottom: 1px solid #c9d5de; vertical-align: top; }
        .schedule-grid th { font-size: 13px; color: #5a6b78; }
        .schedule-grid tr.now { background: #e7f6ef; }
        .schedule-grid .why { color: #5a6b78; font-size: 13px; }
      `}</style>
      <p>
        <Link href="/">Home</Link>
      </p>
      <h1>Schedule</h1>
      <p className="sub">What the two players are on. This page does not change anything.{updated ? ` Updated ${updated}.` : ""}</p>
      {error ? <p>{error}</p> : null}
      <table>
        <thead>
          <tr>
            <th>When</th>
            <th>Player 1</th>
            <th>Player 2</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((row, i) => (
            <tr key={`${row.day}-${row.time}-${i}`} className={row.now ? "now" : ""}>
              <td>
                {row.now ? "Now · " : ""}
                {row.day} {row.time}
                <div className="why">{row.length}</div>
              </td>
              <td>{row.player_1 || "—"}</td>
              <td>{row.player_2 || "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {!rows.length && !error ? <p>Nothing is on the schedule yet.</p> : null}
    </main>
  );
}
