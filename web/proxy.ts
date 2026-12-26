import { NextResponse, type NextRequest } from "next/server";
import { policy, type Chosen } from "@/lib/policy";

const KEPT_FOR_MS = 30_000;
const NOTHING: Chosen = { platforms: {}, settings: {}, connect_sites: [] };

let kept: { until: number; csp: string; blog: boolean; teams: boolean } | undefined;

async function current() {
  if (kept && Date.now() < kept.until) return kept;
  const development = process.env.NODE_ENV === "development";
  try {
    const api = process.env.API_URL ?? "http://127.0.0.1:8000";
    const response = await fetch(`${api}/api/config`, { signal: AbortSignal.timeout(2000) });
    if (!response.ok) throw new Error(`The API answered ${response.status}.`);
    const chosen = (await response.json()) as Chosen & { teams?: boolean };
    kept = { until: Date.now() + KEPT_FOR_MS, csp: await policy(chosen, development), blog: !!chosen.platforms.content, teams: !!chosen.teams };
    return kept;
  } catch {
    // Not kept: the next page asks again.
    // Whether there is a blog or teams is unknown, so their pages ask for themselves.
    return { csp: await policy(NOTHING, development), blog: true, teams: true };
  }
}

/**
 * Sets the policy on every page. It is a header only, so the pages stay prerendered.
 * A page that does not exist is answered here too: the session renders pages in the browser,
 * so notFound() in a page comes too late to set the status.
 */
export async function proxy(request: NextRequest) {
  const { csp, blog, teams } = await current();
  const path = request.nextUrl.pathname;
  const gone = (!blog && /^\/blog(\/|$)/.test(path)) || (!teams && /^\/(teams|invite)(\/|$)/.test(path));
  // Nothing is at this address, so Next.js answers 404 with its not found page.
  const response = gone ? NextResponse.rewrite(new URL("/blog-is-off", request.url)) : NextResponse.next();
  response.headers.set("Content-Security-Policy", csp);
  return response;
}

export const config = { matcher: ["/((?!api|_next/static|_next/image|favicon.ico).*)"] };
