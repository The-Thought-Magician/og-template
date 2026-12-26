/** Our own consent: what the visitor allows, kept in this browser. */
import { useSyncExternalStore } from "react";
import type { Feature } from "@/platforms/platform";

export const KINDS = [
  { id: "statistics", label: "Statistics", detail: "Counts visits, reports errors and tries new features.", features: ["analytics", "browser_errors", "flags"] },
  { id: "help_chat", label: "Help chat", detail: "Shows a chat with our team.", features: ["chat_widget"] },
  { id: "marketing", label: "Marketing", detail: "Measures adverts.", features: [] },
] as const satisfies { id: string; label: string; detail: string; features: Feature[] }[];

export type Kind = (typeof KINDS)[number]["id"];
export type Answers = Partial<Record<Kind, boolean>>;

const KEY = "consent";
const listeners = new Set<() => void>();
// Used when the browser refuses storage, so a choice still holds for the visit.
let unsaved: string | null = null;

function read() {
  try {
    return localStorage.getItem(KEY) ?? unsaved;
  } catch {
    return unsaved;
  }
}

function write(value: string) {
  try {
    localStorage.setItem(KEY, value);
    unsaved = null;
  } catch {
    unsaved = value;
  }
  listeners.forEach((listener) => listener());
}

function subscribe(listener: () => void) {
  listeners.add(listener);
  window.addEventListener("storage", listener);
  return () => {
    listeners.delete(listener);
    window.removeEventListener("storage", listener);
  };
}

/**
 * The chosen platforms that need a yes. A captcha protects the sign up form, and our own flags
 * reach nobody else, so they do not. Embedded content asks where it is shown.
 */
export function optional(platforms: Record<string, string>) {
  const features: string[] = KINDS.flatMap((kind) => [...kind.features]);
  return Object.entries(platforms).filter(([feature, name]) => features.includes(feature) && !(feature === "flags" && name === "own"));
}

function stored(value: string | null, chosen: string): Answers | null {
  try {
    const found = JSON.parse(value!);
    // A yes was for the platforms named then. Another one is a new question.
    return found.for === chosen ? found.answers : null;
  } catch {
    return null;
  }
}

export function useConsent(platforms: Record<string, string>) {
  const value = useSyncExternalStore(subscribe, read);
  const services = optional(platforms);
  const chosen = services.map((service) => service.join("=")).sort().join(",");
  const gpc = (navigator as { globalPrivacyControl?: boolean }).globalPrivacyControl === true;
  const found = stored(value, chosen);
  const answers: Answers = gpc ? {} : (found ?? {});
  return {
    answers,
    gpc,
    used: services.length > 0,
    ask: services.length > 0 && !gpc && !found,
    save: (next: Answers) => write(JSON.stringify({ for: chosen, answers: next })),
  };
}

export const everything = (yes: boolean): Answers => Object.fromEntries(KINDS.map((kind) => [kind.id, yes]));
