import { origin, sendJson, setting, type Settings } from "../platform";
import type { Analytics } from ".";

export const PLATFORM = {
  name: "Plausible",
  docs: "https://plausible.io/docs/events-api",
  tested: "fake",
} as const;

const host = (settings: Settings) => origin(settings.PUBLIC_PLAUSIBLE_HOST || "https://plausible.io");

export const sites = (settings: Settings) => ({ connect: [host(settings)] });

export function connect(settings: Settings): Analytics {
  const domain = setting(settings, "PUBLIC_PLAUSIBLE_DOMAIN");
  const post = (body: object) => sendJson(`${host(settings)}/api/event`, { domain, ...body });
  return {
    pageView: (url) => post({ name: "pageview", url }),
    event: (name, values) => post({ name, url: location.origin + location.pathname, props: { ...values } }),
    // Nothing is stored in the browser.
    forget: () => {},
    stop: () => {},
  };
}
