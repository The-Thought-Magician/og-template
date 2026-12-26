import { loadScript, removeStored, setting, type Settings } from "../platform";
import type { Flags } from ".";

export const PLATFORM = {
  name: "DevCycle",
  docs: "https://docs.devcycle.com/sdk/client-side-sdks/javascript/javascript-gettingstarted/",
  tested: "fake",
} as const;

export const sites = () => ({
  script: ["https://js.devcycle.com"],
  connect: ["https://sdk-api.devcycle.com", "https://config-cdn.devcycle.com", "https://events.devcycle.com"],
});

type Client = { onClientInitialized(): Promise<unknown>; variableValue(flag: string, fallback: unknown): unknown };
type DevCycle = { initializeDevCycle(key: string, user: { user_id: string }): Client };

export function connect(settings: Settings): Flags {
  const key = setting(settings, "PUBLIC_DEVCYCLE_CLIENT_KEY", "dvc_client_");
  let client: Client | undefined;
  return {
    async value(flag, visitor, fallback) {
      await loadScript("https://js.devcycle.com/devcycle.min.js");
      client ??= (window as unknown as { DevCycle: DevCycle }).DevCycle.initializeDevCycle(key, { user_id: visitor });
      await client.onClientInitialized();
      return client.variableValue(flag, fallback);
    },
    stop: () => removeStored(/^dvc[:_]/),
  };
}
