import { origin, removeStored, sendJson, setting, visitorId, type Settings } from "../platform";
import type { Analytics } from ".";

export const PLATFORM = {
  name: "Amplitude",
  docs: "https://amplitude.com/docs/apis/analytics/http-v2",
  tested: "fake",
} as const;

const host = (settings: Settings) => origin(settings.PUBLIC_AMPLITUDE_HOST || "https://api2.amplitude.com");

export const sites = (settings: Settings) => ({ connect: [host(settings)] });

export function connect(settings: Settings): Analytics {
  const key = setting(settings, "PUBLIC_AMPLITUDE_API_KEY");
  const track = (event_type: string, event_properties: object) =>
    sendJson(`${host(settings)}/2/httpapi`, {
      api_key: key,
      events: [{ device_id: visitorId("amplitude_id"), event_type, time: Date.now(), insert_id: crypto.randomUUID(), event_properties }],
    });
  const forget = () => removeStored(/^amplitude_id$/);
  return {
    pageView: (url) => track("page_view", { url }),
    event: (name, values) => track(name, { ...values }),
    forget,
    stop: forget,
  };
}
