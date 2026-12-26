import { send, setting, type Settings } from "../platform";
import type { ErrorCollector } from ".";

export const PLATFORM = {
  name: "Sentry",
  docs: "https://develop.sentry.dev/sdk/foundations/transport/envelopes/",
  tested: "live",
} as const;

// GlitchTip and Bugsink speak the same protocol, so their DSN works here too.
// "live" above means a real GlitchTip took an event. Sentry's own service was not called.
function dsn(settings: Settings) {
  const value = setting(settings, "PUBLIC_SENTRY_DSN", "http");
  const url = new URL(value);
  // The part after a colon is the old secret key.
  if (url.password) throw new Error("PUBLIC_SENTRY_DSN must not hold a secret key.");
  const cut = url.pathname.lastIndexOf("/");
  return { value, key: url.username, base: url.origin + url.pathname.slice(0, cut), project: url.pathname.slice(cut + 1) };
}

export const sites = (settings: Settings) => ({ connect: [new URL(dsn(settings).base).origin] });

export function connect(settings: Settings): ErrorCollector {
  const { value, key, base, project } = dsn(settings);
  return {
    report(report) {
      const event = {
        event_id: report.id,
        timestamp: report.time,
        platform: "javascript",
        level: "error",
        exception: {
          values: [
            {
              type: report.name,
              value: report.message,
              // Sentry wants the newest call last.
              stacktrace: {
                frames: report.stack
                  .map((f) => ({ function: f.function, filename: f.file, lineno: f.line, colno: f.column, in_app: true }))
                  .reverse(),
              },
            },
          ],
        },
        request: { url: report.url, headers: { "User-Agent": report.userAgent } },
      };
      const envelope = [{ event_id: report.id, sent_at: report.time, dsn: value }, { type: "event" }, event];
      send(`${base}/api/${project}/envelope/?sentry_version=7&sentry_key=${key}`, {
        body: envelope.map((line) => JSON.stringify(line) + "\n").join(""),
        headers: { "Content-Type": "application/x-sentry-envelope" },
      });
    },
  };
}
