import { removeStored, send, setting, visitorId, type Settings } from "../platform";
import type { Analytics } from ".";

export const PLATFORM = {
  name: "Woopra",
  docs: "https://docs.woopra.com/reference/track-ce",
  tested: "fake",
} as const;

export const sites = () => ({ connect: ["https://www.woopra.com"] });

export function connect(settings: Settings): Analytics {
  const project = setting(settings, "PUBLIC_WOOPRA_PROJECT");
  const track = (event: string, values: Record<string, string>) => {
    const query = new URLSearchParams({ project, cookie: visitorId("woopra_id"), event, ...values });
    send(`https://www.woopra.com/track/ce/?${query}`, { method: "GET" });
  };
  const forget = () => removeStored(/^woopra_id$/);
  return {
    pageView: (url) => track("pv", { ce_url: new URL(url).pathname }),
    event: (name, values) =>
      track(name, Object.fromEntries(Object.entries({ ...values }).map(([key, value]) => [`ce_${key}`, String(value)]))),
    forget,
    stop: forget,
  };
}
