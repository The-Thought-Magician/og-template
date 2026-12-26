import { loadScript, setting, type Settings } from "../platform";
import type { Captcha } from ".";

export const PLATFORM = {
  name: "Prosopo Procaptcha",
  docs: "https://docs.prosopo.io/en/basics/client-side-rendering/",
  tested: "fake",
} as const;

type Api = { render(element: HTMLElement, options: object): void };

export const sites = () => ({
  script: ["https://*.prosopo.io"],
  frame: ["https://*.prosopo.io"],
  connect: ["https://*.prosopo.io"],
  style: ["https://*.prosopo.io"],
  img: ["https://*.prosopo.io"],
  worker: ["blob:"],
});

export function connect(settings: Settings): Captcha {
  const sitekey = setting(settings, "PUBLIC_PROSOPO_SITE_KEY");
  return {
    async render(element, onToken) {
      await loadScript("https://js.prosopo.io/js/procaptcha.bundle.js", { type: "module" });
      const api = (window as unknown as { procaptcha: Api }).procaptcha;
      const show = () =>
        api.render(element, { siteKey: sitekey, callback: onToken, "expired-callback": () => onToken("") });
      show();
      return () => {
        onToken("");
        // Procaptcha documents no reset call, so the widget is made again.
        element.replaceChildren();
        show();
      };
    },
  };
}
