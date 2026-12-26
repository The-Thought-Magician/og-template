"use client";

import type { ReactNode } from "react";
import type { Board } from "@/lib/api";
import type { Act, Move } from "./use-board";

// A placeholder until the card dialog is built. It is replaced, not extended.
export const CardDialog: (props: { board: Board; cardId: string; version: number; act: Act; move: Move; onClose: () => void }) => ReactNode = () => null;
