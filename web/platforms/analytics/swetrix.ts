import { origin, sendJson, setting, type Settings } from "../platform";
import type { Analytics } from ".";

export const PLATFORM = {
  name: "Swetrix",
  docs: "https://swetrix.com/docs/events-api",
  tested: "fake",
} as const;

const host = (settings: Settings) => origin(settings.PUBLIC_SWETRIX_HOST || "https://api.swetrix.com");

export const sites = (settings: Settings) => ({ connect: [host(settings)] });

export function connect(settings: Settings): Analytics {
  const pid = setting(settings, "PUBLIC_SWETRIX_PROJECT_ID");
  const post = (path: string, body: object) => sendJson(`${host(settings)}/${path}`, { pid, lc: navigator.language, ...body });
  return {
    pageView: (url) => post("log", { pg: new URL(url).pathname }),
    event: (ev, values) => post("log/custom", { ev, pg: location.pathname, meta: { ...values } }),
    // Nothing is stored in the browser.
    forget: () => {},
    stop: () => {},
  };
}
