import { addScript, origin, removeStored, setting, type Settings } from "../platform";
import type { Flags } from ".";

export const PLATFORM = {
  name: "GrowthBook",
  docs: "https://docs.growthbook.io/lib/script-tag",
  tested: "fake",
} as const;

const host = (settings: Settings) => origin(settings.PUBLIC_GROWTHBOOK_API_HOST || "https://cdn.growthbook.io");

export const sites = (settings: Settings) => ({ script: ["https://cdn.jsdelivr.net"], connect: [host(settings)] });

type Book = { getFeatureValue(flag: string, fallback: unknown): unknown };
type Page = { growthbook_config?: object; growthbook_queue?: { push(run: (book: Book) => void): void } };

export function connect(settings: Settings): Flags {
  const clientKey = setting(settings, "PUBLIC_GROWTHBOOK_CLIENT_KEY", "sdk-");
  const apiHost = host(settings);
  let ready: Promise<Book> | undefined;
  return {
    async value(flag, visitor, fallback) {
      ready ??= new Promise((resolve) => {
        const page = window as unknown as Page;
        page.growthbook_config = { attributes: { id: visitor } };
        page.growthbook_queue ??= [] as unknown as NonNullable<Page["growthbook_queue"]>;
        page.growthbook_queue.push(resolve);
        addScript("https://cdn.jsdelivr.net/npm/@growthbook/growthbook/dist/bundles/auto.min.js", {
          "data-client-key": clientKey,
          "data-api-host": apiHost,
        });
      });
      return (await ready).getFeatureValue(flag, fallback);
    },
    stop: () => removeStored(/^gbuuid$|^gbFeatures/),
  };
}
