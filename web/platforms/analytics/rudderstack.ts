import { origin, removeStored, sendJson, setting, visitorId, type Settings } from "../platform";
import type { Analytics } from ".";

export const PLATFORM = {
  name: "RudderStack",
  docs: "https://www.rudderstack.com/docs/api/http-api/",
  tested: "fake",
} as const;

const host = (settings: Settings) => origin(setting(settings, "PUBLIC_RUDDERSTACK_DATA_PLANE_URL"));

export const sites = (settings: Settings) => ({ connect: [host(settings)] });

export function connect(settings: Settings): Analytics {
  const authorization = "Basic " + btoa(`${setting(settings, "PUBLIC_RUDDERSTACK_WRITE_KEY")}:`);
  const post = (path: string, body: object) =>
    sendJson(`${host(settings)}/v1/${path}`, { anonymousId: visitorId("rudderstack_id"), ...body }, { Authorization: authorization });
  const forget = () => removeStored(/^rudderstack_id$/);
  return {
    pageView: (url) => post("page", { properties: { url } }),
    event: (event, values) => post("track", { event, properties: { ...values } }),
    forget,
    stop: forget,
  };
}
