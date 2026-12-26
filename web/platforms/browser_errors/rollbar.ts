import { sendJson, setting, type Settings } from "../platform";
import type { ErrorCollector } from ".";

export const PLATFORM = {
  name: "Rollbar",
  docs: "https://docs.rollbar.com/reference/create-item",
  tested: "fake",
} as const;

export const sites = () => ({ connect: ["https://api.rollbar.com"] });

export function connect(settings: Settings): ErrorCollector {
  // The project token with the post_client_item scope, which can only send.
  const token = setting(settings, "PUBLIC_ROLLBAR_CLIENT_TOKEN");
  return {
    report(report) {
      const data = {
        environment: "production",
        platform: "browser",
        uuid: report.id,
        request: { url: report.url },
        client: { javascript: { browser: report.userAgent } },
        body: {
          trace: {
            exception: { class: report.name, message: report.message },
            // Rollbar wants the newest call last.
            frames: report.stack.map((f) => ({ filename: f.file, lineno: f.line, colno: f.column, method: f.function })).reverse(),
          },
        },
      };
      sendJson("https://api.rollbar.com/api/1/item/", { data }, { "X-Rollbar-Access-Token": token });
    },
  };
}
