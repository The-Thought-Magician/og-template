import { addScript, removeStored, setting, type Settings } from "../platform";
import type { Chat } from ".";

export const PLATFORM = {
  name: "Chatra",
  docs: "https://chatra.com/help/api/",
  tested: "fake",
} as const;

type Chatra = ((...args: unknown[]) => void) & { q?: unknown[] };

export const sites = () => ({
  script: ["https://*.chatra.io"],
  connect: ["https://*.chatra.io", "wss://*.chatra.io"],
  frame: ["https://*.chatra.io"],
  img: ["https://*.chatra.io"],
  style: ["https://*.chatra.io"],
  font: ["https://*.chatra.io"],
  media: ["https://*.chatra.io"],
});

export function connect(settings: Settings): Chat {
  const page = window as unknown as { ChatraID?: string; Chatra?: Chatra };
  page.ChatraID = setting(settings, "PUBLIC_CHATRA_ID");
  const queue = (page.Chatra ??= Object.assign((...args: unknown[]) => void queue.q!.push(args), { q: [] as unknown[] }));
  // The address is the one in Chatra's own package, github.com/chatr/chatra.
  addScript("https://call.chatra.io/chatra.js");
  return {
    open: () => page.Chatra!("openChat", true),
    close: () => page.Chatra!("minimizeWidget"),
    stop() {
      page.Chatra!("kill");
      removeStored(/^chatra/i);
    },
  };
}
