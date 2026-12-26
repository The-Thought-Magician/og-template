import { loadScript, removeStored, setting, type Settings } from "../platform";
import type { Chat } from ".";

export const PLATFORM = {
  name: "Freshchat",
  docs: "https://developers.freshchat.com/web-sdk/",
  tested: "fake",
} as const;

type Widget = {
  init(options: { token: string; host: string }): void;
  open(): void;
  close(): void;
  destroy(): void;
};

const host = "https://wchat.freshchat.com";

export const sites = () => ({
  script: [host],
  connect: [host, "wss://*.freshchat.com"],
  frame: [host],
  img: ["https://*.freshchat.com"],
  style: [host],
  font: [host],
});

export function connect(settings: Settings): Chat {
  const token = setting(settings, "PUBLIC_FRESHCHAT_TOKEN");
  const widget = () => (window as unknown as { fcWidget?: Widget }).fcWidget;
  let stopped = false;
  void loadScript(`${host}/js/widget.js`).then(() => {
    if (!stopped) widget()?.init({ token, host });
  });
  return {
    open: () => widget()?.open(),
    close: () => widget()?.close(),
    stop() {
      stopped = true;
      widget()?.destroy();
      removeStored(/^(fc_|fw_)/);
    },
  };
}
