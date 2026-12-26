import { sendJson, setting, type Settings } from "../platform";
import { lines, type ErrorCollector } from ".";

export const PLATFORM = {
  name: "Loggly",
  docs: "https://documentation.solarwinds.com/en/success_center/loggly/content/admin/http-endpoint.htm",
  tested: "fake",
} as const;

export const sites = () => ({ connect: ["https://logs-01.loggly.com"] });

export function connect(settings: Settings): ErrorCollector {
  const token = encodeURIComponent(setting(settings, "PUBLIC_LOGGLY_CUSTOMER_TOKEN"));
  return {
    report(report) {
      sendJson(`https://logs-01.loggly.com/inputs/${token}/tag/http/`, {
        timestamp: report.time,
        name: report.name,
        message: report.message,
        stack: lines(report),
        url: report.url,
        userAgent: report.userAgent,
      });
    },
  };
}
