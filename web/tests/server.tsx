import { render } from "@testing-library/react";
import { Component, type ReactNode } from "react";
import { vi } from "vitest";
import { SessionProvider } from "@/components/session";

export const json = (body: unknown, status = 200) => Response.json(body, { status });

type Answer = () => Response | Promise<Response>;

/** Answers fetch by "METHOD /path". A list is used in order and its last answer repeats. */
export function serve(routes: Record<string, Answer | Answer[]>) {
  const calls: { route: string; body: unknown; signal?: AbortSignal | null; headers?: HeadersInit }[] = [];
  vi.stubGlobal("fetch", async (path: string, init: RequestInit) => {
    const route = `${init.method} ${path}`;
    calls.push({ route, body: typeof init.body === "string" ? JSON.parse(init.body) : init.body, signal: init.signal, headers: init.headers });
    const answers = [routes[route]].flat();
    const used = calls.filter((call) => call.route === route).length;
    const answer = answers[Math.min(used, answers.length) - 1];
    if (!answer) throw new Error(`no answer for ${route}`);
    return answer();
  });
  return calls;
}

export function stream(...chunks: (string | Uint8Array)[]) {
  return new Response(
    new ReadableStream({
      start(controller) {
        for (const chunk of chunks) {
          controller.enqueue(typeof chunk === "string" ? new TextEncoder().encode(chunk) : chunk);
        }
        controller.close();
      },
    }),
    { headers: { "content-type": "text/event-stream" } },
  );
}

export const config = { app_name: "Acme", insights: true, ai: false, boards: false, tables: false, meetings: false, talk: false, teams: false, payments: true, invoices: false, portal: false, files: false, free_daily_limit: 5, pro_daily_limit: 50, pro_price: null, sign_in: [], realtime: false, platforms: {}, settings: {}, connect_sites: [] };
export const user = { id: "u1", email: "ada@example.com", name: null, email_confirmed: true, plan: "free", used_today: 2, daily_limit: 5, assistant: false };

/** Renders a page inside the session, as the layout does. */
export function open(page: ReactNode, routes: Record<string, Answer | Answer[]> = {}) {
  const calls = serve({ "GET /api/config": () => json(config), "GET /api/auth/me": () => json(user), ...routes });
  render(<SessionProvider>{page}</SessionProvider>);
  return calls;
}

export const signedOut = () => json({ detail: "Log in first." }, 401);

/** The caller is in one team, which holds the form app f1 and gives the caller this role. */
export const inTeam = (role: "owner" | "member" | "viewer" = "owner") => ({
  "GET /api/teams": () => json([{ id: "t1", name: "Home", role, pro: false }]),
  "GET /api/teams/t1/form-apps": () => json([{ id: "f1", table_id: "k1", title: "Contact", open: true, closed_by: null, shared: false, answers: 0, last_answer: null }]),
});

export class Boundary extends Component<{ children: ReactNode }, { digest?: string }> {
  state: { digest?: string } = {};
  static getDerivedStateFromError(error: { digest?: string }) {
    return { digest: error.digest };
  }
  render() {
    return this.state.digest ?? this.props.children;
  }
}

export const notFoundDigest = "NEXT_HTTP_ERROR_FALLBACK;404";
