import { origin, sendJson, setting, type Settings } from "../platform";
import type { ErrorCollector } from ".";

export const PLATFORM = {
  name: "PostHog",
  docs: "https://posthog.com/docs/error-tracking/installation/manual",
  tested: "fake",
} as const;

const host = (settings: Settings) => origin(settings.PUBLIC_POSTHOG_HOST || "https://us.i.posthog.com");

export const sites = (settings: Settings) => ({ connect: [host(settings)] });

export function connect(settings: Settings): ErrorCollector {
  const key = setting(settings, "PUBLIC_POSTHOG_KEY", "phc_");
  return {
    report(report) {
      sendJson(`${host(settings)}/i/v0/e/`, {
        api_key: key,
        event: "$exception",
        // A new id each time: errors are not tied to a visitor.
        distinct_id: report.id,
        properties: {
          $process_person_profile: false,
          $current_url: report.url,
          $exception_list: [
            {
              type: report.name,
              value: report.message,
              mechanism: { handled: false, synthetic: false },
              stacktrace: {
                type: "raw",
                frames: report.stack.map((f) => ({
                  platform: "custom",
                  lang: "javascript",
                  function: f.function,
                  filename: f.file,
                  lineno: f.line,
                  colno: f.column,
                })),
              },
            },
          ],
        },
      });
    },
  };
}
