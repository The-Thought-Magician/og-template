"use client";

import { useCallback, useEffect, useMemo, useReducer, useRef } from "react";
import { useLive } from "@/components/live";
import { useSession } from "@/components/session";
import { api, type ApiError, type Board } from "@/lib/api";
import { moved } from "@/lib/boards";

/** Runs one change, says `done` when it worked and reads the board again. False when it failed. */
export type Act = (change: () => Promise<unknown>, done?: string) => Promise<boolean>;
/** Shows the move at once, sends it, then reads the board again. Answers the failure's sentence, or "" when it worked. */
export type Move = (cardId: string, listId: string, before: string | null) => Promise<string>;

type Pending = { key: number; cardId: string; listId: string; before: string | null; flying: boolean };
type Answer = { board: Board } | { missing: true } | { error: string };

type State = {
  id: string;
  /** The last reading the server answered. */
  saved: Board | null;
  missing: boolean;
  changeError: string;
  readError: string;
  news: string;
  version: number;
  /** A reading or change asked with a ticket at or below this is old. */
  floor: number;
  /** Moves shown on top of `saved` until a reading that came after them is kept. */
  pending: Pending[];
};

type Action =
  | { type: "switch"; id: string; ticket: number }
  | { type: "start"; id: string; move?: Omit<Pending, "flying"> }
  | { type: "finish"; id: string; ticket: number; key?: number; error?: string; news?: string }
  | { type: "read"; id: string; ticket: number; answer: Answer };

function fresh(id: string, version = 0, floor = 0): State {
  return { id, saved: null, missing: false, changeError: "", readError: "", news: "", version, floor, pending: [] };
}

function reduce(state: State, action: Action): State {
  if (action.type === "switch") {
    return action.id === state.id ? state : fresh(action.id, state.version, action.ticket);
  }
  // Answers for a board the page has left are dropped.
  if (action.id !== state.id) return state;
  switch (action.type) {
    case "start":
      return {
        ...state,
        changeError: "",
        news: "",
        pending: action.move ? [...state.pending, { ...action.move, flying: true }] : state.pending,
      };
    case "finish": {
      // A failed move goes back; a sent one stays until a reading that came after it is kept.
      const pending = state.pending
        .filter((item) => !(item.key === action.key && action.error !== undefined))
        .map((item) => (item.key === action.key ? { ...item, flying: false } : item));
      return {
        ...state,
        floor: action.ticket,
        pending,
        changeError: action.error ?? state.changeError,
        news: action.news ?? state.news,
      };
    }
    case "read": {
      // Nothing is kept while a move is still on its way, since its answer may be older than the move.
      if (action.ticket <= state.floor || state.pending.some((item) => item.flying)) return state;
      const base = { ...state, floor: action.ticket, version: state.version + 1 };
      const { answer } = action;
      if ("board" in answer) return { ...base, saved: answer.board, missing: false, readError: "", pending: [] };
      if ("missing" in answer) return { ...base, saved: null, missing: true, readError: "" };
      return { ...base, readError: answer.error };
    }
  }
}

/** The board on the page, its moves and changes. Reads it again when it changes or the page is shown again. */
export function useBoard(id: string) {
  const { fail } = useSession();
  const [state, dispatch] = useReducer(reduce, id, (first) => fresh(first));
  // The board the page shows; null once the page is left.
  const current = useRef<string | null>(null);
  const tickets = useRef(0);
  // Moves are sent one after another, so that two moves of one card keep their order.
  const sending = useRef<Promise<unknown>>(Promise.resolve());

  useEffect(() => {
    current.current = id;
    return () => {
      current.current = null;
    };
  }, [id]);

  useEffect(() => {
    dispatch({ type: "switch", id, ticket: ++tickets.current });
  }, [id]);

  const read = useCallback(async () => {
    if (current.current !== id) return;
    const ticket = ++tickets.current;
    let answer: Answer;
    try {
      answer = { board: await api<Board>("GET", `/api/boards/${id}`) };
    } catch (error) {
      answer = (error as ApiError).status === 404 ? { missing: true } : { error: fail(error) };
    }
    dispatch({ type: "read", id, ticket, answer });
  }, [id, fail]);

  useEffect(() => {
    void read();
  }, [read]);

  useLive("board", read, id);

  useEffect(() => {
    function shown() {
      if (document.visibilityState === "visible") void read();
    }
    document.addEventListener("visibilitychange", shown);
    return () => document.removeEventListener("visibilitychange", shown);
  }, [read]);

  const act: Act = async (change, done = "") => {
    dispatch({ type: "start", id });
    let worked = true;
    try {
      await change();
      dispatch({ type: "finish", id, ticket: ++tickets.current, news: done });
    } catch (error) {
      dispatch({ type: "finish", id, ticket: ++tickets.current, error: fail(error) });
      worked = false;
    }
    await read();
    return worked;
  };

  const move: Move = async (cardId, listId, before) => {
    const key = ++tickets.current;
    dispatch({ type: "start", id, move: { key, cardId, listId, before } });
    const sent = sending.current.then(() => api("POST", `/api/cards/${cardId}/move`, { list_id: listId, before }));
    sending.current = sent.catch(() => undefined);
    let failure = "";
    try {
      await sent;
      dispatch({ type: "finish", id, ticket: ++tickets.current, key, news: "Moved the card." });
    } catch (error) {
      failure = fail(error);
      dispatch({ type: "finish", id, ticket: ++tickets.current, key, error: failure });
    }
    await read();
    return failure;
  };

  // A board that has not been read yet, or belongs to another id, shows nothing.
  const shown = state.id === id ? state : fresh(id);
  const board = useMemo(
    () => shown.saved && shown.pending.reduce((value, item) => moved(value, item.cardId, item.listId, item.before), shown.saved),
    [shown.saved, shown.pending],
  );

  return {
    board,
    missing: shown.missing,
    error: shown.changeError || shown.readError,
    news: shown.news,
    version: shown.version,
    act,
    move,
  };
}
