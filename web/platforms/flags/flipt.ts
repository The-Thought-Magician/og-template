import { origin, setting, type Settings } from "../platform";
import { ask, type Flags } from ".";

export const PLATFORM = {
  name: "Flipt",
  docs: "https://docs.flipt.io/v2/reference/evaluation/boolean-evaluation.md",
  tested: "fake",
} as const;

const server = (settings: Settings) => setting(settings, "PUBLIC_FLIPT_URL").replace(/\/$/, "");

export const sites = (settings: Settings) => ({ connect: [origin(server(settings))] });

/** Boolean flags only. */
export function connect(settings: Settings): Flags {
  const url = server(settings);
  const token = setting(settings, "PUBLIC_FLIPT_CLIENT_TOKEN");
  const namespaceKey = settings.PUBLIC_FLIPT_NAMESPACE || "default";
  return {
    async value(flagKey, entityId) {
      const answer = (await ask(`${url}/evaluate/v1/boolean`, {
        method: "POST",
        headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json", Accept: "application/json" },
        body: JSON.stringify({ namespaceKey, flagKey, entityId, context: {} }),
      })) as { enabled: boolean };
      return answer.enabled;
    },
    stop: () => {},
  };
}
