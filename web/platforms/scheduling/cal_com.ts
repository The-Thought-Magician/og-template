import { addScript } from "../platform";
import type { Scheduling } from ".";

export const PLATFORM = {
  name: "Cal.com",
  docs: "https://raw.githubusercontent.com/calcom/cal.com/main/packages/embeds/embed-snippet/src/index.ts",
  tested: "fake",
} as const;

export const sites = () => ({
  script: ["https://app.cal.com"],
  frame: ["https://app.cal.com", "https://cal.com"],
});

type Cal = ((...args: unknown[]) => void) & { q: unknown[]; ns: Record<string, unknown>; loaded?: boolean };

/** The queue of the documented snippet, until the script replaces it. */
function queue() {
  const page = window as unknown as { Cal?: Cal };
  page.Cal ??= Object.assign((...args: unknown[]) => void page.Cal!.q.push(args), { q: [] as unknown[], ns: {} });
  if (!page.Cal.loaded) {
    page.Cal.loaded = true;
    addScript("https://app.cal.com/embed/embed.js");
  }
  return page.Cal;
}

export function connect(): Scheduling {
  return {
    show: (id) => ({
      render(element) {
        const cal = queue();
        cal("init", { origin: "https://cal.com" });
        cal("inline", { elementOrSelector: element, calLink: id });
      },
    }),
  };
}
