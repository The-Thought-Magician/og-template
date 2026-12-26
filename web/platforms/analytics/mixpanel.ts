import { removeStored, sendJson, setting, visitorId, type Settings } from "../platform";
import type { Analytics } from ".";

export const PLATFORM = {
  name: "Mixpanel",
  docs: "https://docs.mixpanel.com/reference/track-event",
  tested: "fake",
} as const;

// The documented regions are api, api-eu and api-in.
const host = (settings: Settings) => `https://${settings.PUBLIC_MIXPANEL_REGION || "api"}.mixpanel.com`;

export const sites = (settings: Settings) => ({ connect: [host(settings)] });

export function connect(settings: Settings): Analytics {
  const token = setting(settings, "PUBLIC_MIXPANEL_TOKEN");
  const track = (event: string, values: object) =>
    sendJson(`${host(settings)}/track`, [
      { event, properties: { ...values, token, time: Date.now(), distinct_id: visitorId("mixpanel_id"), $insert_id: crypto.randomUUID() } },
    ]);
  const forget = () => removeStored(/^mixpanel_id$/);
  return {
    pageView: (url) => track("page_view", { url }),
    event: (name, values) => track(name, { ...values }),
    forget,
    stop: forget,
  };
}
