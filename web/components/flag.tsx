"use client";

import { useFlag } from "@/lib/flags";

/** Shows its children while the flag is on. */
export function Flag({ name, fallback = false, children }: { name: string; fallback?: boolean; children: React.ReactNode }) {
  return useFlag(name, fallback) ? children : null;
}
