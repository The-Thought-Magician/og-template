"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useLive } from "@/components/live";
import { useSession } from "@/components/session";
import { api, type ApiError, type Book } from "@/lib/api";

/** Runs one change, says `done` when it worked and reads the book again. False when it failed. */
export type BookAct = (change: () => Promise<unknown>, done?: string) => Promise<boolean>;

type Answer = { book: Book } | { missing: true } | { error: string };

/** The book on the page. It is read again after a change, on a live change to it, and when the page is shown again. */
export function useBook(id: string) {
  const { fail } = useSession();
  const [saved, setSaved] = useState<{ id: string; book: Book } | null>(null);
  const [missing, setMissing] = useState(false);
  const [readError, setReadError] = useState("");
  const [changeError, setChangeError] = useState("");
  const [news, setNews] = useState("");
  const [version, setVersion] = useState(0);
  // An answer is kept only when no newer reading has been kept, so an older one never replaces it.
  const asked = useRef(0);
  const kept = useRef(0);

  // An answer that a newer reading has already kept is dropped.
  const keep = useCallback(
    (ticket: number, answer: Answer) => {
      if (ticket < kept.current) return;
      kept.current = ticket;
      if ("book" in answer) {
        setSaved({ id, book: answer.book });
        setMissing(false);
        setReadError("");
        setVersion((count) => count + 1);
      } else if ("missing" in answer) {
        setSaved(null);
        setMissing(true);
      } else {
        setReadError(answer.error);
      }
    },
    [id],
  );

  const read = useCallback(() => {
    const ticket = ++asked.current;
    return api<Book>("GET", `/api/books/${id}`).then(
      (book) => keep(ticket, { book }),
      (failure: ApiError) => keep(ticket, failure.status === 404 ? { missing: true } : { error: fail(failure) }),
    );
  }, [id, fail, keep]);

  useEffect(() => {
    void read();
  }, [read]);

  useLive("book", read, id);

  useEffect(() => {
    function shown() {
      if (document.visibilityState === "visible") void read();
    }
    document.addEventListener("visibilitychange", shown);
    return () => document.removeEventListener("visibilitychange", shown);
  }, [read]);

  const act: BookAct = async (change, done = "") => {
    setChangeError("");
    setNews("");
    let worked = true;
    try {
      await change();
      setNews(done);
    } catch (failure) {
      setChangeError(fail(failure));
      worked = false;
    }
    await read();
    return worked;
  };

  // A book that has not been read yet, or belongs to another id, is not shown.
  return {
    book: saved?.id === id ? saved.book : null,
    missing,
    error: changeError || readError,
    news,
    version,
    act,
  };
}
