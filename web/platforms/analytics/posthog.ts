import { origin, removeStored, sendJson, setting, visitorId, type Settings } from "../platform";
import type { Analytics } from ".";

export const PLATFORM = {
  name: "PostHog",
  docs: "https://posthog.com/docs/api/capture",
  tested: "fake",
} as const;

const host = (settings: Settings) => origin(settings.PUBLIC_POSTHOG_HOST || "https://us.i.posthog.com");

export const sites = (settings: Settings) => ({ connect: [host(settings)] });

export function connect(settings: Settings): Analytics {
  const key = setting(settings, "PUBLIC_POSTHOG_KEY", "phc_");
  const capture = (event: string, properties: object) =>
    sendJson(`${host(settings)}/i/v0/e/`, {
      api_key: key,
      event,
      distinct_id: visitorId("posthog_id"),
      properties: { $process_person_profile: false, ...properties },
    });
  const forget = () => removeStored(/^posthog_id$/);
  return {
    pageView: (url) => capture("$pageview", { $current_url: url }),
    event: (name, values) => capture(name, { ...values }),
    forget,
    stop: forget,
  };
}
