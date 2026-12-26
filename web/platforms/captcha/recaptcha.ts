import { loadScript, setting, type Settings } from "../platform";
import type { Captcha } from ".";

export const PLATFORM = {
  name: "Google reCAPTCHA",
  docs: "https://developers.google.com/recaptcha/docs/display",
  tested: "fake",
} as const;

type Api = {
  ready(then: () => void): void;
  render(element: HTMLElement, options: object): number;
  reset(widget: number): void;
};

// From https://developers.google.com/recaptcha/docs/faq
export const sites = () => ({
  script: ["https://www.google.com/recaptcha/", "https://www.gstatic.com/recaptcha/"],
  frame: ["https://www.google.com/recaptcha/", "https://recaptcha.google.com/recaptcha/"],
});

export function connect(settings: Settings): Captcha {
  const sitekey = setting(settings, "PUBLIC_RECAPTCHA_SITE_KEY");
  return {
    async render(element, onToken) {
      await loadScript("https://www.google.com/recaptcha/api.js?render=explicit");
      const api = (window as unknown as { grecaptcha: Api }).grecaptcha;
      // The script is loaded before the widget code is, which ready() waits for.
      await new Promise<void>((resolve) => api.ready(resolve));
      const widget = api.render(element, { sitekey, callback: onToken, "expired-callback": () => onToken("") });
      return () => {
        onToken("");
        api.reset(widget);
      };
    },
  };
}
