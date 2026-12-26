import { addScript, removeStored, setting, type Settings } from "../platform";
import type { Chat } from ".";

export const PLATFORM = {
  name: "Intercom",
  docs: "https://developers.intercom.com/installing-intercom/web/installation",
  tested: "fake",
} as const;

type Intercom = ((...args: unknown[]) => void) & { q?: unknown[] };

// From https://www.intercom.com/help/en/articles/3894-using-intercom-with-content-security-policy
export const sites = () => ({
  script: ["https://app.intercom.io", "https://widget.intercom.io", "https://js.intercomcdn.com"],
  connect: [
    "https://*.intercom.io",
    "wss://*.intercom.io",
    "https://*.intercom-messenger.com",
    "wss://*.intercom-messenger.com",
    "https://*.messenger.intercom-chat.com",
    "wss://*.nexus.intercom-chat.com",
    "https://*.intercomcdn.com",
    "https://*.intercomcdn.eu",
    "https://uploads.intercomusercontent.com",
  ],
  frame: ["https://intercom-sheets.com", "https://www.intercom-reporting.com"],
  img: ["https://*.intercomcdn.com", "https://*.intercomcdn.eu", "https://*.intercomusercontent.com", "https://*.intercomassets.com"],
  font: ["https://js.intercomcdn.com", "https://fonts.intercomcdn.com"],
  media: ["https://js.intercomcdn.com", "https://downloads.intercomcdn.com"],
  worker: ["blob:"],
});

export function connect(settings: Settings): Chat {
  const id = setting(settings, "PUBLIC_INTERCOM_APP_ID");
  const page = window as unknown as { Intercom?: Intercom };
  // The queue of the documented snippet, until the script replaces it.
  const intercom = (page.Intercom ??= Object.assign((...args: unknown[]) => void intercom.q!.push(args), { q: [] as unknown[] }));
  intercom("boot", { app_id: id });
  addScript(`https://widget.intercom.io/widget/${encodeURIComponent(id)}`);
  return {
    open: () => page.Intercom!("show"),
    close: () => page.Intercom!("hide"),
    stop() {
      page.Intercom!("shutdown");
      removeStored(/^intercom[-.]/);
    },
  };
}
