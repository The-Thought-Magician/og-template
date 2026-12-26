import { sendJson, setting, type Settings } from "../platform";
import type { ErrorCollector } from ".";

export const PLATFORM = {
  name: "Raygun",
  docs: "https://raygun.com/documentation/product-guides/crash-reporting/api/",
  tested: "fake",
} as const;

export const sites = () => ({ connect: ["https://api.raygun.com"] });

export function connect(settings: Settings): ErrorCollector {
  const key = setting(settings, "PUBLIC_RAYGUN_API_KEY");
  return {
    report(report) {
      const details = {
        client: { name: "app", version: "1", clientUrl: location.origin },
        error: {
          className: report.name,
          message: report.message,
          stackTrace: report.stack.map((f) => ({ fileName: f.file, lineNumber: f.line, columnNumber: f.column, methodName: f.function })),
        },
        request: { url: report.url, headers: { "User-Agent": report.userAgent } },
      };
      sendJson("https://api.raygun.com/entries", { occurredOn: report.time, details }, { "X-ApiKey": key });
    },
  };
}
