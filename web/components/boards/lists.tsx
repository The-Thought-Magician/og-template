"use client";

import type { ReactNode } from "react";
import type { Board } from "@/lib/api";
import type { Act, Move } from "./use-board";

// A placeholder until the lists are built. It is replaced, not extended.
export const Lists: (props: { board: Board; act: Act; move: Move; onOpen: (cardId: string) => void }) => ReactNode = () => null;
