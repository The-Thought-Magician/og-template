import { ApiError, request, UNREADABLE, type Message } from "./api";

const LOST = "The connection was lost before the answer finished. Try again.";

function parse(data: string) {
  try {
    return JSON.parse(data);
  } catch {
    throw new ApiError(200, UNREADABLE);
  }
}

export async function streamChat(id: string, content: string, onText: (text: string) => void, signal: AbortSignal) {
  return ((await streamAnswer(`/api/insights/${id}/messages`, content, onText, signal)) as { messages: Message[] }).messages;
}

/** Reads a chat event stream. Returns what the last event, `done`, holds. */
export async function streamAnswer(path: string, content: string, onText: (text: string) => void, signal: AbortSignal) {
  const response = await request("POST", path, { content }, signal);
  return readEvents(response, (_, data) => onText((data as { text: string }).text));
}

/**
 * Reads a server-sent event stream and passes each event to `onEvent`, until the `done` event,
 * whose data is returned. An `error` event is raised with its sentence. A stream that ends first is lost.
 */
export async function readEvents(response: Response, onEvent: (event: string, data: unknown) => void): Promise<unknown> {
  if (!response.body) throw new ApiError(200, LOST);
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let event = "";
  let data = "";
  while (true) {
    const chunk = await reader.read().catch(() => {
      throw new ApiError(200, LOST);
    });
    if (chunk.done) throw new ApiError(200, LOST);
    const lines = (buffer + decoder.decode(chunk.value, { stream: true })).split("\n");
    buffer = lines.pop()!;
    for (const line of lines.map((raw) => raw.replace(/\r$/, ""))) {
      if (line.startsWith("event: ")) event = line.slice(7);
      else if (line.startsWith("data: ")) data = line.slice(6);
      else if (line === "" && event) {
        const payload = parse(data);
        if (event === "done") return payload;
        if (event === "error") throw new ApiError(200, payload.detail);
        onEvent(event, payload);
        event = "";
      }
    }
  }
}
