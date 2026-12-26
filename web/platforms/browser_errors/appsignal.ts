import { sendJson, setting, type Settings } from "../platform";
import { lines, type ErrorCollector } from ".";

export const PLATFORM = {
  name: "AppSignal",
  docs: "https://docs.appsignal.com/api/public-endpoint/errors.html",
  tested: "fake",
} as const;

export const sites = () => ({ connect: ["https://appsignal-endpoint.net"] });

export function connect(settings: Settings): ErrorCollector {
  // The front-end API key, not the push key of the server.
  const key = encodeURIComponent(setting(settings, "PUBLIC_APPSIGNAL_FRONTEND_KEY"));
  return {
    report(report) {
      sendJson(`https://appsignal-endpoint.net/errors?api_key=${key}`, {
        timestamp: Math.floor(Date.parse(report.time) / 1000),
        namespace: "frontend",
        language: "javascript",
        error: { name: report.name, message: report.message, backtrace: lines(report) },
        tags: { url: report.url },
        environment: { agent: report.userAgent },
      });
    },
  };
}
