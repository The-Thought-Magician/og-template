import { expect, test } from "vitest";
import { streamChat } from "@/lib/stream";
import { json, serve, stream } from "./server";

const route = "POST /api/insights/i1/messages";
const messages = [{ id: "m1" }, { id: "m2" }];
const done = `event: done\ndata: ${JSON.stringify({ messages })}\n\n`;
const lost = "The connection was lost before the answer finished. Try again.";

function ask() {
  const texts: string[] = [];
  const result = streamChat("i1", "Why?", (text) => texts.push(text), new AbortController().signal);
  return { texts, result };
}

test("sends the question, reports text and returns the saved messages", async () => {
  const calls = serve({
    [route]: () => stream('event: text\ndata: {"text":"Yes"}\n\n', 'event: text\ndata: {"text":", "}\n\n' + done),
  });
  const { texts, result } = ask();
  await expect(result).resolves.toEqual(messages);
  expect(texts).toEqual(["Yes", ", "]);
  expect(calls[0].body).toEqual({ content: "Why?" });
});

test("handles events and multi-byte characters split at every byte, with CRLF", async () => {
  const wire = `: ping\r\nevent: text\r\ndata: {"text":"café 東京"}\r\n\r\n${done.replaceAll("\n", "\r\n")}`;
  const bytes = new TextEncoder().encode(wire);
  serve({ [route]: () => stream(...Array.from(bytes, (byte) => new Uint8Array([byte]))) });
  const { texts, result } = ask();
  await expect(result).resolves.toEqual(messages);
  expect(texts).toEqual(["café 東京"]);
});

test("throws the sentence of an error event", async () => {
  serve({ [route]: () => stream('event: error\ndata: {"detail":"The AI service is busy."}\n\n') });
  await expect(ask().result).rejects.toThrow("The AI service is busy.");
});

test("throws the server's sentence when the request is refused", async () => {
  serve({ [route]: () => json({ detail: "You reached today's limit." }, 429) });
  await expect(ask().result).rejects.toMatchObject({ status: 429, message: "You reached today's limit." });
});

test("treats a stream that just ends as an error", async () => {
  serve({ [route]: () => stream('event: text\ndata: {"text":"Ye"}\n\n') });
  await expect(ask().result).rejects.toThrow(lost);
});

test("treats an answer without a body as an error", async () => {
  serve({ [route]: () => new Response(null) });
  await expect(ask().result).rejects.toThrow(lost);
});

test("treats a broken connection as an error", async () => {
  const broken = new ReadableStream({
    pull(controller) {
      controller.error(new TypeError("terminated"));
    },
  });
  serve({ [route]: () => new Response(broken) });
  await expect(ask().result).rejects.toThrow(lost);
});

test("treats an unreadable event as an error", async () => {
  serve({ [route]: () => stream("event: text\ndata: <html>\n\n") });
  await expect(ask().result).rejects.toThrow("The server sent an answer the app could not read. Try again.");
});
