import { addScript, removeStored, setting, type Settings } from "../platform";
import type { Chat } from ".";

export const PLATFORM = {
  name: "LiveChat",
  docs: "https://platform.text.com/docs/extending-chat-widget/javascript-api",
  tested: "fake",
} as const;

type Widget = { _q: unknown[]; _h: null; _v: string; call(...args: unknown[]): void };
type LiveChat = { __lc?: { license: number }; LiveChatWidget?: Widget };

export const sites = () => ({
  script: ["https://*.livechatinc.com"],
  connect: ["https://*.livechatinc.com", "wss://*.livechatinc.com"],
  frame: ["https://*.livechatinc.com"],
  img: ["https://*.livechatinc.com", "https://*.livechat-files.com"],
  style: ["https://*.livechatinc.com"],
  font: ["https://*.livechatinc.com"],
});

export function connect(settings: Settings): Chat {
  const page = window as unknown as LiveChat;
  page.__lc = { license: Number(setting(settings, "PUBLIC_LIVECHAT_LICENSE")) };
  // The queue of the documented snippet, until the script takes over.
  page.LiveChatWidget ??= {
    _q: [],
    _h: null,
    _v: "2.0",
    call(...args) {
      this._q.push(["call", args]);
    },
  };
  addScript("https://cdn.livechatinc.com/tracking.js");
  return {
    open: () => page.LiveChatWidget!.call("maximize"),
    close: () => page.LiveChatWidget!.call("minimize"),
    stop() {
      page.LiveChatWidget!.call("destroy");
      removeStored(/^__lc/);
    },
  };
}
