import { NextResponse } from "next/server";
import { policy, type Chosen } from "@/lib/policy";

const KEPT_FOR_MS = 30_000;
const NOTHING: Chosen = { platforms: {}, settings: {}, connect_sites: [] };

let kept: { until: number; value: string } | undefined;

async function current() {
  if (kept && Date.now() < kept.until) return kept.value;
  const development = process.env.NODE_ENV === "development";
  try {
    const api = process.env.API_URL ?? "http://127.0.0.1:8000";
    const response = await fetch(`${api}/api/config`, { signal: AbortSignal.timeout(2000) });
    if (!response.ok) throw new Error(`The API answered ${response.status}.`);
    kept = { until: Date.now() + KEPT_FOR_MS, value: await policy(await response.json(), development) };
    return kept.value;
  } catch {
    // Not kept: the next page asks again.
    return policy(NOTHING, development);
  }
}

/** Sets the policy on every page. It is a header only, so the pages stay prerendered. */
export async function proxy() {
  const response = NextResponse.next();
  response.headers.set("Content-Security-Policy", await current());
  return response;
}

export const config = { matcher: ["/((?!api|_next/static|_next/image|favicon.ico).*)"] };
