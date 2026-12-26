import { addScript, removeStored, setting, type Settings } from "../platform";
import type { Chat } from ".";

export const PLATFORM = {
  name: "JivoChat",
  docs: "https://www.jivochat.com/docs/widget/",
  tested: "fake",
} as const;

type Jivo = {
  jivo_api?: { open(): void; close(): void; clearHistory(): void };
  jivo_destroy?: () => void;
};

export const sites = () => ({
  script: ["https://*.jivosite.com", "https://*.jivochat.com"],
  connect: ["https://*.jivosite.com", "wss://*.jivosite.com", "https://*.jivochat.com", "wss://*.jivochat.com"],
  frame: ["https://*.jivosite.com", "https://*.jivochat.com"],
  img: ["https://*.jivosite.com", "https://*.jivochat.com"],
  style: ["https://*.jivosite.com"],
  font: ["https://*.jivosite.com"],
  media: ["https://*.jivosite.com"],
});

export function connect(settings: Settings): Chat {
  const page = window as unknown as Jivo;
  addScript(`https://code.jivosite.com/widget/${encodeURIComponent(setting(settings, "PUBLIC_JIVOCHAT_WIDGET_ID"))}`);
  return {
    open: () => page.jivo_api?.open(),
    close: () => page.jivo_api?.close(),
    stop() {
      page.jivo_api?.clearHistory();
      page.jivo_destroy?.();
      removeStored(/^jv_/);
    },
  };
}
