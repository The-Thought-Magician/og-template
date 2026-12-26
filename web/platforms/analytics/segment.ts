import { origin, removeStored, sendJson, setting, visitorId, type Settings } from "../platform";
import type { Analytics } from ".";

export const PLATFORM = {
  name: "Segment",
  docs: "https://www.twilio.com/docs/segment/connections/sources/catalog/libraries/server/http-api",
  tested: "fake",
} as const;

const host = (settings: Settings) => origin(settings.PUBLIC_SEGMENT_HOST || "https://api.segment.io");

export const sites = (settings: Settings) => ({ connect: [host(settings)] });

export function connect(settings: Settings): Analytics {
  const writeKey = setting(settings, "PUBLIC_SEGMENT_WRITE_KEY");
  const post = (path: string, body: object) =>
    sendJson(`${host(settings)}/v1/${path}`, { writeKey, anonymousId: visitorId("segment_id"), ...body });
  const forget = () => removeStored(/^segment_id$/);
  return {
    pageView: (url) => post("page", { properties: { url } }),
    event: (event, values) => post("track", { event, properties: { ...values } }),
    forget,
    stop: forget,
  };
}
