import { sendJson, setting, type Settings } from "../platform";
import type { ErrorCollector } from ".";

export const PLATFORM = {
  name: "Airbrake",
  docs: "https://docs.airbrake.io/docs/devops-tools/api/",
  tested: "fake",
} as const;

export const sites = () => ({ connect: ["https://api.airbrake.io"] });

export function connect(settings: Settings): ErrorCollector {
  const project = encodeURIComponent(setting(settings, "PUBLIC_AIRBRAKE_PROJECT_ID"));
  const key = encodeURIComponent(setting(settings, "PUBLIC_AIRBRAKE_PROJECT_KEY"));
  return {
    report(report) {
      sendJson(`https://api.airbrake.io/api/v3/projects/${project}/notices?key=${key}`, {
        errors: [
          {
            type: report.name,
            message: report.message,
            backtrace: report.stack.map((f) => ({ file: f.file, line: f.line, column: f.column, function: f.function })),
          },
        ],
        context: { url: report.url, userAgent: report.userAgent },
      });
    },
  };
}
