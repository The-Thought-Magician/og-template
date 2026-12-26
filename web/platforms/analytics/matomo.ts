import { origin, removeStored, send, setting, visitorId, type Settings } from "../platform";
import type { Analytics } from ".";

export const PLATFORM = {
  name: "Matomo",
  docs: "https://developer.matomo.org/api-reference/tracking-api",
  tested: "fake",
} as const;

const address = (settings: Settings) => setting(settings, "PUBLIC_MATOMO_URL").replace(/\/$/, "");

export const sites = (settings: Settings) => ({ connect: [origin(address(settings))] });

// The visitor id must be 16 hexadecimal characters.
const newId = () => crypto.randomUUID().replaceAll("-", "").slice(0, 16);

export function connect(settings: Settings): Analytics {
  const idsite = setting(settings, "PUBLIC_MATOMO_SITE_ID");
  const track = (values: Record<string, string>) => {
    const query = new URLSearchParams({ idsite, rec: "1", apiv: "1", send_image: "0", _id: visitorId("matomo_id", newId), ...values });
    send(`${address(settings)}/matomo.php?${query}`, { method: "GET" });
  };
  const forget = () => removeStored(/^matomo_id$/);
  return {
    pageView: (url) => track({ url, action_name: new URL(url).pathname }),
    event: (name, values) =>
      track({ url: location.origin + location.pathname, ca: "1", e_c: "app", e_a: name, e_n: JSON.stringify({ ...values }) }),
    forget,
    stop: forget,
  };
}
