"use client";

import { usePathname } from "next/navigation";
import { useEffect } from "react";
import { KINDS, optional, useConsent } from "@/lib/consent";
import { allow, forgetAll, reportError, visited } from "@/lib/platforms";
import { useSession } from "./session";

/** Runs the platforms the visitor allows. Renders nothing. */
export function Platforms() {
  const { platforms, settings } = useSession().config;
  const { answers } = useConsent(platforms);
  const pathname = usePathname();
  const wanted = JSON.stringify(
    Object.fromEntries(
      optional(platforms).filter(([feature]) =>
        KINDS.some((kind) => (kind.features as readonly string[]).includes(feature) && answers[kind.id]),
      ),
    ),
  );

  useEffect(() => {
    const onError = (event: ErrorEvent) => reportError(event.error ?? event.message);
    const onRejection = (event: PromiseRejectionEvent) => reportError(event.reason);
    window.addEventListener("error", onError);
    window.addEventListener("unhandledrejection", onRejection);
    return () => {
      window.removeEventListener("error", onError);
      window.removeEventListener("unhandledrejection", onRejection);
      forgetAll();
    };
  }, []);

  useEffect(() => {
    visited(location.origin + pathname);
  }, [pathname]);

  useEffect(() => {
    // A vendor script cannot be unloaded, so a fresh page is the sure way to stop it.
    if (!allow(JSON.parse(wanted), settings)) location.reload();
  }, [wanted, settings]);

  return null;
}
