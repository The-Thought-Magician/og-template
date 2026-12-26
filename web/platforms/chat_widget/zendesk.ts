import { addScript, removeStored, setting, type Settings } from "../platform";
import type { Chat } from ".";

export const PLATFORM = {
  name: "Zendesk",
  docs: "https://developer.zendesk.com/api-reference/widget-messaging/web/core/",
  tested: "fake",
} as const;

type Zendesk = { zE?: (...args: string[]) => void };

// From https://developer.zendesk.com/documentation/zendesk-web-widget-sdks/sdks/web/csp/
export const sites = () => {
  const hosts = ["https://*.zdassets.com", "https://*.zendesk.com", "https://*.smooch.io", "https://*.zdusercontent.com"];
  return {
    script: hosts,
    connect: [...hosts, "wss://*.zendesk.com", "wss://api.smooch.io"],
    frame: hosts,
    img: hosts,
    style: hosts,
    font: hosts,
    media: [...hosts, "blob:"],
  };
};

export function connect(settings: Settings): Chat {
  const key = encodeURIComponent(setting(settings, "PUBLIC_ZENDESK_WIDGET_KEY"));
  addScript(`https://static.zdassets.com/ekr/snippet.js?key=${key}`, { id: "ze-snippet" });
  const zE = (...args: string[]) => (window as unknown as Zendesk).zE?.(...args);
  return {
    open: () => zE("messenger", "open"),
    close: () => zE("messenger", "close"),
    stop() {
      zE("messenger:set", "cookies", "none");
      removeStored(/^(ZD-|__zlc)/);
    },
  };
}
