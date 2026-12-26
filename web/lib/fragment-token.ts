"use client";

import { useEffect, useState, useSyncExternalStore } from "react";

const noSubscribe = () => () => {};

/** False on the server and during hydration, so a page can render its browser-only part after the first paint. */
export function useIsClient() {
  return useSyncExternalStore(noSubscribe, () => true, () => false);
}

/**
 * The token from the address fragment, removed from the address by an effect.
 * The state keeps it, so the second run of a strict-mode effect changes nothing.
 * Only use it in a component that renders after useIsClient is true.
 */
export function useFragmentToken() {
  const [token] = useState(() => new URLSearchParams(window.location.hash.slice(1)).get("token") || null);
  useEffect(() => {
    if (token) window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
  }, [token]);
  return token;
}
