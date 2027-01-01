"use client";

import { type ReactNode, useEffect, useRef, useState } from "react";
import { request, type Said } from "@/lib/api";
import { streamAnswer } from "@/lib/stream";
import { useSession } from "../session";
import { VoiceNote } from "./voice";
import { Talk } from "@/components/talk";

// Plain text only: a link or an image made by the model could carry private words away.
function Line({ role, text }: { role: Said["role"]; text: string }) {
  const mine = role === "user";
  return (
    <li className={mine ? "ml-auto w-fit max-w-[85%] rounded-lg border border-border bg-surface px-3 py-2" : "max-w-prose"}>
      <span className="sr-only">{mine ? "You: " : "Assistant: "}</span>
      <span className="whitespace-pre-wrap">{text}</span>
    </li>
  );
}

type Props = { messages: Said[]; stopped: boolean; voiceSeconds: number | null; reload: () => Promise<void>; spending: ReactNode };

export function AssistantChat({ messages, stopped, voiceSeconds, reload, spending }: Props) {
  const { fail } = useSession();
  const [draft, setDraft] = useState("");
  const [pending, setPending] = useState<{ question: string; answer: string; before: Said[] } | null>(null);
  const [error, setError] = useState("");
  const current = useRef<AbortController>(null);

  useEffect(() => () => current.current?.abort(), []);

  async function send(spoken?: string) {
    const question = spoken ?? draft.trim();
    if (!question) return;
    // An answer is still being written, so the spoken words wait in the box.
    if (pending) return setDraft(question);
    const controller = new AbortController();
    current.current = controller;
    if (spoken === undefined) setDraft("");
    setError("");
    setPending({ question, answer: "", before: messages });
    try {
      await streamAnswer(
        "/api/assistant/messages",
        question,
        (piece) => setPending((now) => ({ ...now!, answer: now!.answer + piece })),
        controller.signal,
      );
    } catch (error) {
      if (controller.signal.aborted) return;
      setDraft(question);
      setError(fail(error));
    }
    // Even a failed answer can have asked for an approval or saved something.
    await reload();
    setPending(null);
  }

  async function newChat() {
    setError("");
    try {
      await request("POST", "/api/assistant/new");
      await reload();
    } catch (error) {
      setError(fail(error));
    }
  }

  return (
    // On a computer the chat fills the rest of the section: the messages scroll and the box stays at the bottom.
    <section aria-labelledby="chat" className="flex min-h-0 flex-1 flex-col gap-3">
      <div className="flex shrink-0 flex-wrap items-center justify-between gap-3">
        <h2 id="chat" className="sr-only">
          Chat
        </h2>
        {spending}
        <button className="button-quiet ml-auto" disabled={pending !== null} onClick={newChat}>
          New chat
        </button>
      </div>
      <div role="log" aria-live="polite" aria-busy={pending !== null} className="min-h-0 flex-1 overflow-y-auto">
        <ul className="flex flex-col gap-4 py-1">
          {/* A live update can bring the saved question while it is still being answered. */}
          {(pending?.before ?? messages).map((message) => (
            <Line key={message.id} role={message.role} text={message.text} />
          ))}
          {pending && (
            <>
              <Line role="user" text={pending.question} />
              <Line role="assistant" text={pending.answer || "Writing"} />
            </>
          )}
        </ul>
      </div>
      {error && (
        <p role="alert" className="shrink-0">
          {error}
        </p>
      )}
      <form
        className="flex shrink-0 flex-wrap items-end gap-2 border-t border-border pt-3"
        onSubmit={(event) => {
          event.preventDefault();
          send();
        }}
      >
        <label className="field min-w-0 flex-1">
          Your message
          <input className="input" maxLength={10000} readOnly={pending !== null} value={draft} onChange={(e) => setDraft(e.target.value)} />
          <Talk />
        </label>
        <button className="button" disabled={pending !== null || stopped}>
          Send
        </button>
      </form>
      {voiceSeconds !== null && <VoiceNote limit={voiceSeconds} disabled={pending !== null || stopped} onHeard={send} />}
    </section>
  );
}
