import { loadScript, removeStored, setting, type Settings } from "../platform";
import type { Flags } from ".";

export const PLATFORM = {
  name: "ConfigCat",
  docs: "https://configcat.com/docs/sdk-reference/js/",
  tested: "fake",
} as const;

export const sites = () => ({
  script: ["https://cdn.jsdelivr.net"],
  connect: ["https://cdn-global.configcat.com", "https://cdn-eu.configcat.com"],
});

type ConfigCat = {
  getClient(key: string): { getValueAsync(flag: string, fallback: unknown, user: object): Promise<unknown> };
  User: new (id: string) => object;
};

export function connect(settings: Settings): Flags {
  const key = setting(settings, "PUBLIC_CONFIGCAT_SDK_KEY");
  return {
    async value(flag, visitor, fallback) {
      await loadScript("https://cdn.jsdelivr.net/npm/configcat-js@latest/dist/configcat.min.js");
      const configcat = (window as unknown as { configcat: ConfigCat }).configcat;
      return configcat.getClient(key).getValueAsync(flag, fallback, new configcat.User(visitor));
    },
    stop: () => removeStored(/configcat/i),
  };
}
