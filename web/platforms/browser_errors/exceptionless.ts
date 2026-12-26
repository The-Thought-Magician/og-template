import { origin, sendJson, setting, type Settings } from "../platform";
import { lines, type ErrorCollector } from ".";

export const PLATFORM = {
  name: "Exceptionless",
  docs: "https://exceptionless.com/docs/api/posting-events/",
  tested: "fake",
} as const;

const host = (settings: Settings) => origin(settings.PUBLIC_EXCEPTIONLESS_HOST || "https://api.exceptionless.com");

export const sites = (settings: Settings) => ({ connect: [host(settings)] });

export function connect(settings: Settings): ErrorCollector {
  // A client-scoped token, which can only send events.
  const token = setting(settings, "PUBLIC_EXCEPTIONLESS_CLIENT_TOKEN");
  return {
    report(report) {
      const event = {
        type: "error",
        date: report.time,
        "@simple_error": { message: report.message, type: report.name, stack_trace: lines(report).join("\n") },
        data: { url: report.url, userAgent: report.userAgent },
      };
      sendJson(`${host(settings)}/api/v2/events`, event, { Authorization: `Bearer ${token}` });
    },
  };
}
