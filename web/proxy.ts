import { NextResponse, type NextRequest } from "next/server";
import { blog } from "@/lib/content";
import { policy, type Chosen } from "@/lib/policy";

const KEPT_FOR_MS = 30_000;
const NOTHING: Chosen = { platforms: {}, settings: {}, connect_sites: [] };

let kept: { until: number; csp: string; blog: boolean; teams: boolean } | undefined;

const api = () => process.env.API_URL ?? "http://127.0.0.1:8000";

const FRAMED = /^\/form\/embed\/([0-9a-f-]{36})$/i;
// What the API may answer: nobody, or https sites only. Anything else would end the directive or let everyone in.
const SITES = /^frame-ancestors ('none'|https:\/\/[a-z0-9.-]+(:\d+)?( https:\/\/[a-z0-9.-]+(:\d+)?)*)$/i;

/** The sites that may show this form in a frame, as its maker listed them. Nobody while that is unknown. */
async function framers(form: string) {
  try {
    const response = await fetch(`${api()}/api/forms/${form}/frame`, { signal: AbortSignal.timeout(2000) });
    const sites = response.ok ? (await response.text()).trim() : "";
    return SITES.test(sites) ? sites : "frame-ancestors 'none'";
  } catch {
    return "frame-ancestors 'none'";
  }
}

async function current() {
  if (kept && Date.now() < kept.until) return kept;
  const development = process.env.NODE_ENV === "development";
  try {
    const response = await fetch(`${api()}/api/config`, { signal: AbortSignal.timeout(2000) });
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
 * False for a blog post that is not there, so the proxy answers 404 for it.
 * Another path is true, and so is a failing content system: its page then answers the error.
 */
async function postThere(path: string) {
  const slug = /^\/blog\/([^/]+)$/.exec(path)?.[1];
  if (!slug) return true;
  try {
    const content = await blog();
    let name: string;
    try {
      name = decodeURIComponent(slug);
    } catch {
      return false;
    }
    return !!content && !!(await content.read(name));
  } catch {
    return true;
  }
}

/**
 * Sets the policy on every page. It is a header only, so the pages stay prerendered.
 * A page that does not exist is answered here too: the session renders pages in the browser,
 * so notFound() in a page comes too late to set the status.
 */
export async function proxy(request: NextRequest) {
  const { csp, blog: blogOn, teams } = await current();
  const path = request.nextUrl.pathname;
  const missingPost = blogOn && !(await postThere(path));
  const gone = (!blogOn && /^\/blog(\/|$)/.test(path)) || missingPost || (!teams && /^\/(teams|invite)(\/|$)/.test(path));
  // Nothing is at this address, so Next.js answers 404 with its not found page.
  const response = gone ? NextResponse.rewrite(new URL("/blog-is-off", request.url)) : NextResponse.next();
  const form = FRAMED.exec(path)?.[1];
  response.headers.set("Content-Security-Policy", form ? csp.replace("frame-ancestors 'none'", await framers(form)) : csp);
  return response;
}

export const config = { matcher: ["/((?!api|_next/static|_next/image|favicon.ico).*)"] };
