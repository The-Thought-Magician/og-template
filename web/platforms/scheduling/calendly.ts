import { loadScript } from "../platform";
import { path, type Scheduling } from ".";

export const PLATFORM = {
  name: "Calendly",
  docs: "https://developer.calendly.com/api-docs/overview/embedding/getting-started",
  tested: "fake",
} as const;

export const sites = () => ({
  script: ["https://assets.calendly.com"],
  frame: ["https://calendly.com"],
});

type Calendly = { initInlineWidget(options: { url: string; parentElement: HTMLElement }): void };

export function connect(): Scheduling {
  return {
    show: (id) => ({
      async render(element) {
        await loadScript("https://assets.calendly.com/assets/external/widget.js");
        const calendly = (window as unknown as { Calendly: Calendly }).Calendly;
        calendly.initInlineWidget({ url: `https://calendly.com/${path(id)}`, parentElement: element });
      },
    }),
  };
}
