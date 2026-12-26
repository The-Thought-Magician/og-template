import { addScript, removeStored, setting, type Settings } from "../platform";
import type { Chat } from ".";

export const PLATFORM = {
  name: "Crisp",
  docs: "https://docs.crisp.chat/guides/chatbox-sdks/web-sdk/dollar-crisp/",
  tested: "fake",
} as const;

type Crisp = { $crisp?: unknown[]; CRISP_WEBSITE_ID?: string };

// From https://docs.crisp.chat/guides/others/whitelisting-our-systems/crisp-domain-names/
export const sites = () => ({
  script: ["https://*.crisp.chat"],
  connect: ["https://*.crisp.chat", "wss://*.relay.crisp.chat", "wss://*.relay.rescue.crisp.chat"],
  frame: ["https://*.crisp.chat", "https://*.crisp.help"],
  img: ["https://*.crisp.chat"],
  style: ["https://*.crisp.chat"],
  font: ["https://*.crisp.chat"],
  worker: ["blob:", "https://*.crisp.chat"],
  media: ["https://*.crisp.chat"],
});

export function connect(settings: Settings): Chat {
  const page = window as unknown as Crisp;
  const crisp = (page.$crisp ??= []);
  page.CRISP_WEBSITE_ID = setting(settings, "PUBLIC_CRISP_WEBSITE_ID");
  addScript("https://client.crisp.chat/l.js");
  return {
    open: () => crisp.push(["do", "chat:open"]),
    close: () => crisp.push(["do", "chat:close"]),
    stop() {
      crisp.push(["do", "session:reset"]);
      removeStored(/^crisp-client/);
    },
  };
}
