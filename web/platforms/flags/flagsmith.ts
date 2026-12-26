import { origin, setting, type Settings } from "../platform";
import { ask, type Flags } from ".";

export const PLATFORM = {
  name: "Flagsmith",
  docs: "https://docs.flagsmith.com/integrating-with-flagsmith/flagsmith-api-overview/flags-api/code-examples",
  tested: "fake",
} as const;

const server = (settings: Settings) => origin(settings.PUBLIC_FLAGSMITH_URL || "https://edge.api.flagsmith.com");

export const sites = (settings: Settings) => ({ connect: [server(settings)] });

type Flag = { feature: { name: string }; enabled: boolean; feature_state_value: unknown };

export function connect(settings: Settings): Flags {
  const url = server(settings);
  // The client-side environment key. The API refuses to publish a server key.
  const key = setting(settings, "PUBLIC_FLAGSMITH_ENVIRONMENT_KEY");
  return {
    async value(flag, identifier, fallback) {
      const answer = (await ask(`${url}/api/v1/identities/`, {
        method: "POST",
        headers: { "X-Environment-Key": key, "Content-Type": "application/json" },
        body: JSON.stringify({ identifier, traits: [] }),
      })) as { flags: Flag[] };
      const found = answer.flags.find(({ feature }) => feature.name === flag);
      if (!found) return undefined;
      return typeof fallback === "boolean" ? found.enabled : found.enabled ? found.feature_state_value : undefined;
    },
    stop: () => {},
  };
}
