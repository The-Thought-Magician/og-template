import { loadScript, setting, type Settings } from "../platform";
import type { Captcha } from ".";

export const PLATFORM = {
  name: "hCaptcha",
  docs: "https://docs.hcaptcha.com/",
  tested: "fake",
} as const;

type Api = {
  render(element: HTMLElement, options: object): string;
  reset(widget: string): void;
};

export const sites = () => ({
  script: ["https://hcaptcha.com", "https://*.hcaptcha.com"],
  frame: ["https://hcaptcha.com", "https://*.hcaptcha.com"],
  style: ["https://hcaptcha.com", "https://*.hcaptcha.com"],
  connect: ["https://hcaptcha.com", "https://*.hcaptcha.com"],
});

export function connect(settings: Settings): Captcha {
  const sitekey = setting(settings, "PUBLIC_HCAPTCHA_SITE_KEY");
  return {
    async render(element, onToken) {
      await loadScript("https://js.hcaptcha.com/1/api.js?render=explicit");
      const api = (window as unknown as { hcaptcha: Api }).hcaptcha;
      const widget = api.render(element, { sitekey, callback: onToken, "expired-callback": () => onToken("") });
      return () => {
        onToken("");
        api.reset(widget);
      };
    },
  };
}
