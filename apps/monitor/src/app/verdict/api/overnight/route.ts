import { proxyVerdict } from "@/lib/verdictProxy";
import { NextRequest } from "next/server";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

export function GET(req: NextRequest) {
  return proxyVerdict(req, ["api", "overnight"]);
}
