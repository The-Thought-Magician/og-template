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
  return (await streamAnswer(`/api/insights/${id}/messages`, content, onText, signal)).messages as Message[];
}

/** Reads a chat event stream. Returns what the last event, `done`, holds. */
export async function streamAnswer(path: string, content: string, onText: (text: string) => void, signal: AbortSignal) {
  const response = await request("POST", path, { content }, signal);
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
        onText(payload.text);
        event = "";
      }
    }
  }
}
