import { addElement, addScript, setting, type Settings } from "../platform";
import type { Comments } from ".";

export const PLATFORM = {
  name: "Disqus",
  docs: "https://help.disqus.com/en/articles/1717112-universal-embed-code",
  tested: "fake",
} as const;

const name = (settings: Settings) => setting(settings, "PUBLIC_DISQUS_SHORTNAME").replace(/[^a-z0-9-]/gi, "");

export const sites = (settings: Settings) => ({
  script: [`https://${name(settings)}.disqus.com`, "https://*.disquscdn.com"],
  style: ["https://*.disquscdn.com"],
  frame: ["https://disqus.com"],
  img: ["https://*.disquscdn.com", "https://referrer.disqus.com"],
  connect: ["https://links.services.disqus.com"],
});

type Config = (this: { page: { url?: string; identifier?: string } }) => void;

export function connect(settings: Settings): Comments {
  const shortname = name(settings);
  return {
    show: (id) => ({
      render(element) {
        addElement(element, "div", { id: "disqus_thread" });
        const config: Config = function () {
          this.page.url = location.origin + location.pathname;
          this.page.identifier = id;
        };
        (window as unknown as { disqus_config: Config }).disqus_config = config;
        addScript(`https://${shortname}.disqus.com/embed.js`, { "data-timestamp": String(Date.now()) }, undefined, element);
      },
    }),
  };
}
