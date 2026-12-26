import { sendJson, setting, type Settings } from "../platform";
import type { ErrorCollector } from ".";

export const PLATFORM = {
  name: "Honeybadger",
  docs: "https://docs.honeybadger.io/api/reporting-exceptions/",
  tested: "fake",
} as const;

export const sites = () => ({ connect: ["https://api.honeybadger.io"] });

export function connect(settings: Settings): ErrorCollector {
  const key = setting(settings, "PUBLIC_HONEYBADGER_API_KEY");
  return {
    report(report) {
      const body = {
        notifier: { name: "app", url: location.origin, version: "1" },
        error: {
          class: report.name,
          message: report.message,
          backtrace: report.stack.map((f) => ({ number: String(f.line), file: f.file, method: f.function })),
        },
        request: { url: report.url, cgi_data: { HTTP_USER_AGENT: report.userAgent } },
      };
      sendJson("https://api.honeybadger.io/v1/notices", body, { "X-API-Key": key, Accept: "application/json" });
    },
  };
}
