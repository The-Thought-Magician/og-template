import { loadScript, setting, type Settings } from "../platform";
import type { Analytics } from ".";

export const PLATFORM = {
  name: "Fathom Analytics",
  docs: "https://usefathom.com/docs/script/script-advanced",
  tested: "fake",
} as const;

type Fathom = {
  trackPageview(options: { url: string; referrer: string }): void;
  trackEvent(name: string): void;
};

export const sites = () => ({ script: ["https://cdn.usefathom.com"], connect: ["https://cdn.usefathom.com"], img: ["https://cdn.usefathom.com"] });

export function connect(settings: Settings): Analytics {
  const loaded = loadScript("https://cdn.usefathom.com/script.js", {
    "data-site": setting(settings, "PUBLIC_FATHOM_SITE_ID"),
    // Page views are sent by us, with the address cleaned.
    "data-auto": "false",
  });
  let stopped = false;
  const fathom = (use: (fathom: Fathom) => void) =>
    void loaded.then(() => {
      const found = (window as { fathom?: Fathom }).fathom;
      if (found && !stopped) use(found);
    });
  return {
    pageView: (url) => fathom((f) => f.trackPageview({ url, referrer: "" })),
    // Fathom events carry a name, and no values except a sum of money.
    event: (name) => fathom((f) => f.trackEvent(name)),
    // Nothing is stored in the browser.
    forget: () => {},
    stop: () => {
      stopped = true;
    },
  };
}
