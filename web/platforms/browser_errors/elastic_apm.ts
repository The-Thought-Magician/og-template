import { origin, send, setting, type Settings } from "../platform";
import type { ErrorCollector } from ".";

export const PLATFORM = {
  name: "Elastic APM",
  docs: "https://www.elastic.co/docs/solutions/observability/apm/elastic-apm-events-intake-api",
  tested: "fake",
} as const;

const host = (settings: Settings) => origin(setting(settings, "PUBLIC_ELASTIC_APM_URL"));

export const sites = (settings: Settings) => ({ connect: [host(settings)] });

export function connect(settings: Settings): ErrorCollector {
  const name = setting(settings, "PUBLIC_ELASTIC_APM_SERVICE");
  return {
    report(report) {
      const metadata = { service: { name, agent: { name: "app", version: "1" } } };
      const error = {
        id: report.id,
        timestamp: Date.parse(report.time) * 1000,
        exception: {
          type: report.name,
          message: report.message,
          stacktrace: report.stack.map((f) => ({ filename: f.file, lineno: f.line, colno: f.column, function: f.function })),
        },
        context: { page: { url: report.url } },
      };
      send(`${host(settings)}/intake/v2/rum/events`, {
        body: `${JSON.stringify({ metadata })}\n${JSON.stringify({ error })}\n`,
        headers: { "Content-Type": "application/x-ndjson" },
      });
    },
  };
}
