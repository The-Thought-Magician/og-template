"use client";

import { useEffect, useRef, useState } from "react";
import type { Insight } from "@/lib/api";
import { streamChat } from "@/lib/stream";
import { useSession } from "./session";
import { Talk } from "@/components/talk";

const SPEAKERS = { user: "You", assistant: "Assistant" };

function Line({ role, content, muted }: { role: keyof typeof SPEAKERS; content: string; muted?: boolean }) {
  if (role === "user") {
    return (
      <li className="ml-auto w-fit max-w-[85%] rounded-lg border border-border bg-surface px-3 py-2">
        <span className="sr-only">{SPEAKERS.user}: </span>
        <span className="whitespace-pre-wrap">{content}</span>
      </li>
    );
  }
  // The AI is told to write plain text, but sometimes still marks words as bold.
  return (
    <li className="max-w-prose">
      <span className="sr-only">{SPEAKERS.assistant}: </span>
      <span className={`whitespace-pre-wrap ${muted ? "text-muted" : ""}`}>{content.replaceAll("**", "")}</span>
    </li>
  );
}

export function Chat({ insight }: { insight: Insight }) {
  const { fail } = useSession();
  const [messages, setMessages] = useState(insight.messages);
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState<{ question: string; answer: string } | null>(null);
  const [error, setError] = useState("");
  const request = useRef<AbortController>(null);

  useEffect(() => () => request.current?.abort(), []);

  async function send(text: string) {
    const question = text.trim();
    if (!question) return;
    const controller = new AbortController();
    request.current = controller;
    setError("");
    setPending({ question, answer: "" });
    try {
      const saved = await streamChat(
        insight.id,
        question,
        (piece) => setPending((now) => ({ question, answer: now!.answer + piece })),
        controller.signal,
      );
      setMessages((now) => [...now, ...saved]);
    } catch (error) {
      if (controller.signal.aborted) return;
      setDraft((now) => now || question);
      setError(fail(error));
    }
    setPending(null);
  }

  return (
    <>
      <section className="mt-8 border-t border-border pt-6">
        <h2 className="text-base">Ask about this</h2>
        <div role="log" aria-live="polite" aria-busy={pending !== null}>
          <ul className="mt-3 flex flex-col gap-4">
            {messages.map((message) => (
              <Line key={message.id} role={message.role} content={message.content} />
            ))}
            {pending && (
              <>
                <Line role="user" content={pending.question} />
                <Line role="assistant" content={pending.answer || "Writing"} muted={!pending.answer} />
              </>
            )}
          </ul>
        </div>
        <div className="mt-4 flex flex-wrap gap-2">
          {insight.suggestions.map((suggestion) => (
            <button key={suggestion} className="button-quiet" disabled={pending !== null} onClick={() => send(suggestion)}>
              {suggestion}
            </button>
          ))}
        </div>
      </section>
      {/* Outside the section, so that it also stays in view while the report is read. Below 1024px it stands on top of the phone's bottom bar, which is 56px high. */}
      <div className="sticky bottom-0 mt-4 border-t max-lg:bottom-[calc(3.5rem+env(safe-area-inset-bottom))] border-border bg-background pt-3 pb-[max(1rem,env(safe-area-inset-bottom))]">
        {error && (
          <p role="alert" className="mb-4">
            {error}
          </p>
        )}
        <form
          className="flex flex-wrap items-end gap-2"
          onSubmit={(event) => {
            event.preventDefault();
            setDraft("");
            send(draft);
          }}
        >
          <label className="field min-w-0 flex-1">
            Your question
            <input
              className="input"
              maxLength={2000}
              readOnly={pending !== null}
              value={draft}
              onChange={(e) => setDraft(e.target.value)}
            />
            <Talk />
          </label>
          <button className="button" disabled={pending !== null}>
            Send
          </button>
        </form>
      </div>
    </>
  );
}
