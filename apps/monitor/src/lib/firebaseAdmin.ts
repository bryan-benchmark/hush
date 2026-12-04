import { existsSync, readFileSync } from "node:fs";
import { cert, getApps, initializeApp, type App } from "firebase-admin/app";
import { getAuth } from "firebase-admin/auth";
import { getFirestore } from "firebase-admin/firestore";

function app() {
  if (!getApps().length) initializeApp({ projectId: process.env.FIREBASE_PROJECT_ID || "hushdev" });
  return getApps()[0]!;
}

function serviceAccountApp(): App | null {
  const name = "waitlist";
  const existing = getApps().find((item) => item.name === name);
  if (existing) return existing;
  const paths = [
    process.env.OHUSH_GCP_SA_JSON,
    process.env.GOOGLE_APPLICATION_CREDENTIALS,
    "C:\\OHushData\\farm\\gcp_sa.json",
    "C:\\OHushData\\farm\\service_account.json",
  ];
  for (const path of paths) {
    if (!path || !existsSync(path)) continue;
    const json = JSON.parse(readFileSync(path, "utf8")) as {
      project_id?: string;
      client_email?: string;
      private_key?: string;
    };
    if (!json.client_email || !json.private_key) continue;
    const projectId = json.project_id || process.env.FIREBASE_PROJECT_ID || "hushdev";
    return initializeApp(
      {
        credential: cert({
          projectId,
          clientEmail: json.client_email,
          privateKey: json.private_key,
        }),
        projectId,
      },
      name,
    );
  }
  return null;
}

export function waitlistDb() {
  return getFirestore(serviceAccountApp() ?? app());
}

export function adminAuth() {
  return getAuth(app());
}

export function adminDb() {
  return getFirestore(app());
}
