import { loadScript, setting, type Settings } from "../platform";
import type { Captcha } from ".";

export const PLATFORM = {
  name: "Cloudflare Turnstile",
  docs: "https://developers.cloudflare.com/turnstile/get-started/client-side-rendering/",
  tested: "fake",
} as const;

type Api = {
  render(element: HTMLElement, options: object): string;
  reset(widget: string): void;
};

// From https://developers.cloudflare.com/turnstile/reference/content-security-policy/
export const sites = () => ({
  script: ["https://challenges.cloudflare.com"],
  frame: ["https://challenges.cloudflare.com"],
});

export function connect(settings: Settings): Captcha {
  const sitekey = setting(settings, "PUBLIC_TURNSTILE_SITE_KEY");
  return {
    async render(element, onToken) {
      await loadScript("https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit");
      const api = (window as unknown as { turnstile: Api }).turnstile;
      const widget = api.render(element, { sitekey, callback: onToken, "expired-callback": () => onToken("") });
      return () => {
        onToken("");
        api.reset(widget);
      };
    },
  };
}
