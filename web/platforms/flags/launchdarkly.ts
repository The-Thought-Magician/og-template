import { removeStored, setting, type Settings } from "../platform";
import type { Flags } from ".";

export const PLATFORM = {
  name: "LaunchDarkly",
  docs: "https://launchdarkly.com/docs/sdk/client-side/javascript",
  tested: "fake",
} as const;

export const sites = () => ({
  connect: ["https://clientsdk.launchdarkly.com", "https://clientstream.launchdarkly.com", "https://events.launchdarkly.com"],
});

export function connect(settings: Settings): Flags {
  const clientSideId = setting(settings, "PUBLIC_LAUNCHDARKLY_CLIENT_SIDE_ID");
  let started: Promise<{ variation(flag: string, fallback: unknown): unknown }> | undefined;
  async function start(key: string) {
    const { createClient } = await import("@launchdarkly/js-client-sdk");
    const client = createClient(clientSideId, { kind: "user", key });
    client.start();
    await client.waitForInitialization({ timeout: 2 });
    return client;
  }
  return {
    async value(flag, visitor, fallback) {
      started ??= start(visitor);
      return (await started).variation(flag, fallback);
    },
    stop: () => removeStored(/^ld[:_]/),
  };
}
