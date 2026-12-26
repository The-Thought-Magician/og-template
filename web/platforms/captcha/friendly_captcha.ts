import { loadScript, setting, type Settings } from "../platform";
import type { Captcha } from ".";

export const PLATFORM = {
  name: "Friendly Captcha",
  docs: "https://developer.friendlycaptcha.com/docs/v2/getting-started/install",
  tested: "fake",
} as const;

type Widget = {
  addEventListener(event: string, listener: (event: CustomEvent<{ response: string }>) => void): void;
  reset(): void;
};
type Api = { createWidget(options: { element: HTMLElement; sitekey: string }): Widget };

// From https://developer.friendlycaptcha.com/docs/v2/guides/csp
export const sites = () => ({
  script: ["https://cdn.jsdelivr.net"],
  frame: ["https://*.frcapi.com"],
});

export function connect(settings: Settings): Captcha {
  const sitekey = setting(settings, "PUBLIC_FRIENDLY_CAPTCHA_SITE_KEY");
  return {
    async render(element, onToken) {
      await loadScript("https://cdn.jsdelivr.net/npm/@friendlycaptcha/sdk@1.1.5/site.min.js", { type: "module" });
      const api = (window as unknown as { frcaptcha: Api }).frcaptcha;
      // The site script leaves the documented SDK as window.frcaptcha.
      const widget = api.createWidget({ element, sitekey });
      widget.addEventListener("frc:widget.complete", (event) => onToken(event.detail.response));
      widget.addEventListener("frc:widget.expire", () => onToken(""));
      return () => {
        onToken("");
        widget.reset();
      };
    },
  };
}
