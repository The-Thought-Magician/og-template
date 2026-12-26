import { addScript, removeStored, setting, type Settings } from "../platform";
import type { Analytics } from ".";

export const PLATFORM = {
  name: "Google Analytics 4",
  docs: "https://developers.google.com/tag-platform/gtagjs/reference",
  tested: "fake",
} as const;

type Tagged = { dataLayer?: unknown[]; [disable: `ga-disable-${string}`]: boolean | undefined };

export const sites = () => ({
  script: ["https://www.googletagmanager.com"],
  connect: ["https://www.googletagmanager.com", "https://*.google-analytics.com", "https://*.google.com"],
  img: ["https://www.googletagmanager.com", "https://*.google-analytics.com"],
});

export function connect(settings: Settings): Analytics {
  const id = setting(settings, "PUBLIC_GA4_MEASUREMENT_ID", "G-");
  const page = window as unknown as Tagged;
  const layer = (page.dataLayer ??= []);
  // gtag.js reads the arguments object itself, so an array would be ignored.
  const gtag: (...args: unknown[]) => void = function () {
    // eslint-disable-next-line prefer-rest-params
    layer.push(arguments);
  };
  gtag("js", new Date());
  gtag("config", id, { send_page_view: false });
  addScript(`https://www.googletagmanager.com/gtag/js?id=${encodeURIComponent(id)}`);
  const forget = () => removeStored(/^_ga/);
  return {
    pageView: (url) => {
      gtag("set", { page_location: url, page_referrer: "" });
      gtag("event", "page_view", { page_location: url });
    },
    event: (name, values) => gtag("event", name, { ...values }),
    forget,
    stop: () => {
      page[`ga-disable-${id}`] = true;
      forget();
    },
  };
}
