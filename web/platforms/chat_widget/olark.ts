import { addScript, removeStored, setting, type Settings } from "../platform";
import type { Chat } from ".";

export const PLATFORM = {
  name: "Olark",
  docs: "https://olark.com/api",
  tested: "fake",
} as const;

type Olark = ((...args: unknown[]) => void) & {
  identify?(id: string): void;
  _?: { s: unknown[]; t: number[]; c: object; l: string; i?: string };
};

// From https://olark.com/help/csp-support
export const sites = () => ({
  script: ["https://*.olark.com"],
  connect: ["https://*.olark.com"],
  frame: ["https://*.olark.com"],
  img: ["https://*.olark.com", "https://olark-file-uploads.s3-us-west-1.amazonaws.com"],
  style: ["https://*.olark.com"],
  font: ["https://*.olark.com"],
});

const loader = "static.olark.com/jsclient/loader.js";

export function connect(settings: Settings): Chat {
  const id = setting(settings, "PUBLIC_OLARK_SITE_ID");
  const page = window as unknown as { olark?: Olark };
  if (!page.olark) {
    // The queue of the snippet at https://olark.com/help/html, which the loader reads.
    const queue = { s: [] as unknown[], t: [Date.now()], c: {}, l: loader, i: id };
    page.olark = Object.assign((...args: unknown[]) => void (queue.s.push(args), queue.t.push(Date.now())), {
      _: queue,
      identify: (site: string) => page.olark!("identify", site),
    });
  }
  addScript(`https://${loader}`);
  page.olark.identify?.(id);
  return {
    open: () => page.olark!("api.box.expand"),
    close: () => page.olark!("api.box.shrink"),
    stop() {
      page.olark!("api.box.hide");
      removeStored(/^(wcsid|hblid|olfsk|_ok|olk)/);
    },
  };
}
