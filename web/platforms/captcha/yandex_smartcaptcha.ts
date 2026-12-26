import { loadScript, setting, type Settings } from "../platform";
import type { Captcha } from ".";

export const PLATFORM = {
  name: "Yandex SmartCaptcha",
  docs: "https://yandex.cloud/en/docs/smartcaptcha/concepts/widget-methods",
  tested: "fake",
} as const;

type Api = {
  render(element: HTMLElement, options: object): number;
  reset(widget: number): void;
};

export const sites = () => ({
  script: ["https://smartcaptcha.cloud.yandex.ru"],
  frame: ["https://smartcaptcha.cloud.yandex.ru"],
  connect: ["https://smartcaptcha.cloud.yandex.ru"],
  img: ["https://smartcaptcha.cloud.yandex.ru"],
  style: ["https://smartcaptcha.cloud.yandex.ru"],
});

export function connect(settings: Settings): Captcha {
  const sitekey = setting(settings, "PUBLIC_YANDEX_SMARTCAPTCHA_SITE_KEY");
  return {
    async render(element, onToken) {
      await loadScript("https://smartcaptcha.cloud.yandex.ru/captcha.js?render=onload");
      const api = (window as unknown as { smartCaptcha: Api }).smartCaptcha;
      const widget = api.render(element, { sitekey, callback: onToken });
      return () => {
        onToken("");
        api.reset(widget);
      };
    },
  };
}
