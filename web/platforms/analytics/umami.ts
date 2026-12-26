import { origin, sendJson, setting, type Settings } from "../platform";
import type { Analytics } from ".";

export const PLATFORM = {
  name: "Umami",
  docs: "https://umami.is/docs/api/sending-stats",
  tested: "fake",
} as const;

const host = (settings: Settings) => origin(settings.PUBLIC_UMAMI_HOST || "https://gateway.umami.is");

export const sites = (settings: Settings) => ({ connect: [host(settings)] });

export function connect(settings: Settings): Analytics {
  const website = setting(settings, "PUBLIC_UMAMI_WEBSITE_ID");
  const post = (url: string, more: object) =>
    sendJson(`${host(settings)}/api/send`, {
      type: "event",
      payload: {
        website,
        url,
        hostname: location.hostname,
        language: navigator.language,
        screen: `${screen.width}x${screen.height}`,
        ...more,
      },
    });
  return {
    pageView: (url) => post(new URL(url).pathname, {}),
    event: (name, values) => post(location.pathname, { name, data: { ...values } }),
    // Nothing is stored in the browser.
    forget: () => {},
    stop: () => {},
  };
}
