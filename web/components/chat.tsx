"use client";

import { useEffect, useRef, useState } from "react";
import type { Insight } from "@/lib/api";
import { streamChat } from "@/lib/stream";
import { useSession } from "./session";

const SPEAKERS = { user: "You", assistant: "Assistant" };

function Line({ role, content }: { role: keyof typeof SPEAKERS; content: string }) {
  return (
    <li className={role === "user" ? "border-l-2 border-border pl-3" : ""}>
      <span className="text-sm font-semibold">{SPEAKERS[role]}: </span>
      <span className="whitespace-pre-wrap">{content}</span>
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
    <section className="mt-10 border-t border-border pt-6">
      <h2>Ask about this</h2>
      <div role="log" aria-live="polite" aria-busy={pending !== null}>
        <ul className="mt-3 flex flex-col gap-3">
          {messages.map((message) => (
            <Line key={message.id} role={message.role} content={message.content} />
          ))}
          {pending && (
            <>
              <Line role="user" content={pending.question} />
              <Line role="assistant" content={pending.answer || "Writing"} />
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
      {error && (
        <p role="alert" className="mt-4">
          {error}
        </p>
      )}
      <form
        className="mt-4 flex flex-wrap items-end gap-2"
        onSubmit={(event) => {
          event.preventDefault();
          setDraft("");
          send(draft);
        }}
      >
        <label className="flex min-w-0 flex-1 flex-col gap-1">
          Your question
          <input
            className="input"
            maxLength={2000}
            readOnly={pending !== null}
            value={draft}
            onChange={(e) => setDraft(e.target.value)}
          />
        </label>
        <button className="button" disabled={pending !== null}>
          Send
        </button>
      </form>
    </section>
  );
}
