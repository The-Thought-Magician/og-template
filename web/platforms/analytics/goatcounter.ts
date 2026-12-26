import { origin, send, setting, type Settings } from "../platform";
import type { Analytics } from ".";

export const PLATFORM = {
  name: "GoatCounter",
  docs: "https://www.goatcounter.com/help/pixel",
  tested: "fake",
} as const;

const host = (settings: Settings) => origin(setting(settings, "PUBLIC_GOATCOUNTER_URL"));

export const sites = (settings: Settings) => ({ connect: [host(settings)] });

export function connect(settings: Settings): Analytics {
  const base = host(settings);
  const count = (values: Record<string, string>) => {
    const query = new URLSearchParams({ ...values, rnd: crypto.randomUUID() });
    send(`${base}/count?${query}`, { method: "GET" });
  };
  return {
    pageView: (url) => count({ p: new URL(url).pathname }),
    // GoatCounter has no event values.
    event: (name) => count({ p: name, event: "true" }),
    // Nothing is stored in the browser.
    forget: () => {},
    stop: () => {},
  };
}
