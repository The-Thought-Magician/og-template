import { addScript, removeStored, setting, type Settings } from "../platform";
import type { Chat } from ".";

export const PLATFORM = {
  name: "Tawk.to",
  docs: "https://developer.tawk.to/jsapi/",
  tested: "fake",
} as const;

type Tawk = { maximize?(): void; minimize?(): void; shutdown?(): void };

// From https://docs.tawk.help/article/why-are-images-not-showing-up-in-the-widget
export const sites = () => ({
  script: ["https://*.tawk.to", "https://cdn.jsdelivr.net"],
  connect: ["https://*.tawk.to", "wss://*.tawk.to"],
  frame: ["https://*.tawk.to"],
  img: ["https://*.tawk.to", "https://cdn.jsdelivr.net", "https://tawk.link", "https://s3.amazonaws.com"],
  style: ["https://*.tawk.to", "https://fonts.googleapis.com", "https://cdn.jsdelivr.net"],
  font: ["https://*.tawk.to", "https://fonts.gstatic.com"],
});

export function connect(settings: Settings): Chat {
  const property = encodeURIComponent(setting(settings, "PUBLIC_TAWK_PROPERTY_ID"));
  const widget = encodeURIComponent(setting(settings, "PUBLIC_TAWK_WIDGET_ID"));
  const page = window as unknown as { Tawk_API?: Tawk; Tawk_LoadStart?: Date };
  page.Tawk_API ??= {};
  page.Tawk_LoadStart = new Date();
  // The address and attribute are those of tawk.to's own loader in github.com/tawk/tawk-messenger-react.
  addScript(`https://embed.tawk.to/${property}/${widget}`, { crossorigin: "*" });
  return {
    open: () => page.Tawk_API?.maximize?.(),
    close: () => page.Tawk_API?.minimize?.(),
    stop() {
      page.Tawk_API?.shutdown?.();
      removeStored(/^(twk_|Tawk)/);
    },
  };
}
