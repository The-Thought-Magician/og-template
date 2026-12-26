import { loadScript, origin, removeStored, setting, type Settings } from "../platform";
import type { Chat } from ".";

export const PLATFORM = {
  name: "Chatwoot",
  docs: "https://www.chatwoot.com/docs/product/channels/live-chat/integrations/vue",
  tested: "fake",
} as const;

type Chatwoot = {
  chatwootSDK?: { run(options: { websiteToken: string; baseUrl: string }): void };
  $chatwoot?: { toggle(state: "open" | "close"): void; reset(): void };
};

const base = (settings: Settings) => origin(settings.PUBLIC_CHATWOOT_URL || "https://app.chatwoot.com");

export const sites = (settings: Settings) => {
  const host = base(settings);
  return {
    script: [host],
    connect: [host, host.replace(/^http/, "ws")],
    frame: [host],
    img: [host],
    style: [host],
  };
};

export function connect(settings: Settings): Chat {
  const websiteToken = setting(settings, "PUBLIC_CHATWOOT_WEBSITE_TOKEN");
  const baseUrl = base(settings);
  const page = window as unknown as Chatwoot;
  void loadScript(`${baseUrl}/packs/js/sdk.js`).then(() => page.chatwootSDK?.run({ websiteToken, baseUrl }));
  return {
    open: () => page.$chatwoot?.toggle("open"),
    close: () => page.$chatwoot?.toggle("close"),
    stop() {
      page.$chatwoot?.reset();
      removeStored(/^cw_/);
    },
  };
}
