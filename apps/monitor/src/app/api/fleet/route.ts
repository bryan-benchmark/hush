import { NextResponse } from "next/server";
import { adminDb } from "@/lib/firebaseAdmin";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

function ageSec(utc: unknown): number | null {
  if (!utc || typeof utc !== "string") return null;
  const t = Date.parse(utc);
  if (Number.isNaN(t)) return null;
  return Math.max(0, (Date.now() - t) / 1000);
}

export async function GET() {
  try {
    const db = adminDb();
    const [machinesSnap, hbSnap, alertsSnap, scheduleSnap] = await Promise.all([
      db.collection("fleet_machines").get(),
      db.collection("fleet_heartbeats").get(),
      db.collection("fleet_alerts").where("open", "==", true).limit(40).get(),
      db.collection("fleet_schedule").doc("current").get(),
    ]);

    const machines = machinesSnap.docs.map((d) => ({ id: d.id, ...d.data() }));
    const heartbeats = hbSnap.docs.map((d) => {
      const data = d.data();
      return {
        id: d.id,
        ...data,
        age_s: ageSec(data.utc),
      };
    });
    const alerts = alertsSnap.docs.map((d) => ({ id: d.id, ...d.data() }));
    const schedule = scheduleSnap.exists ? scheduleSnap.data() : null;

    return NextResponse.json({
      ok: true,
      utc: new Date().toISOString(),
      machines,
      heartbeats,
      alerts,
      schedule,
    });
  } catch (err) {
    const message = err instanceof Error ? err.message : String(err);
    return NextResponse.json({ ok: false, error: message }, { status: 500 });
  }
}
