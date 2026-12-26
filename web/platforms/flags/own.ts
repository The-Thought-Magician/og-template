import { setting, type Settings } from "../platform";
import type { Flags } from ".";

export const PLATFORM = {
  name: "Our own flags",
  docs: "docs/browser-platforms.md",
  tested: "live",
} as const;

export const sites = () => ({});

/** Flags come with the API's settings: PUBLIC_FLAGS={"new-home": true}. */
export function connect(settings: Settings): Flags {
  const flags = JSON.parse(setting(settings, "PUBLIC_FLAGS")) as Record<string, unknown>;
  return {
    value: async (flag) => (Object.hasOwn(flags, flag) ? flags[flag] : undefined),
    stop: () => {},
  };
}
