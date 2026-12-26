import { vi } from "vitest";

export const json = (body: unknown, status = 200) => Response.json(body, { status });

type Answer = () => Response | Promise<Response>;

/** Answers fetch by "METHOD /path". A list is used in order and its last answer repeats. */
export function serve(routes: Record<string, Answer | Answer[]>) {
  const calls: { route: string; body: unknown; signal?: AbortSignal | null }[] = [];
  vi.stubGlobal("fetch", async (path: string, init: RequestInit) => {
    const route = `${init.method} ${path}`;
    calls.push({ route, body: init.body && JSON.parse(init.body as string), signal: init.signal });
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
