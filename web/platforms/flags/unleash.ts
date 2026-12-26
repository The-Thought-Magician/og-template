import { origin, setting, type Settings } from "../platform";
import { ask, type Flags } from ".";

export const PLATFORM = {
  name: "Unleash",
  docs: "https://docs.getunleash.io/api/get-frontend-features",
  tested: "fake",
} as const;

const server = (settings: Settings) => setting(settings, "PUBLIC_UNLEASH_URL").replace(/\/$/, "");

export const sites = (settings: Settings) => ({ connect: [origin(server(settings))] });

type Toggle = { name: string; enabled: boolean; variant?: { enabled: boolean; payload?: { type: string; value: string } } };

export function connect(settings: Settings): Flags {
  const url = server(settings);
  const token = setting(settings, "PUBLIC_UNLEASH_FRONTEND_TOKEN");
  return {
    async value(flag, visitor, fallback) {
      const address = `${url}/api/frontend?userId=${encodeURIComponent(visitor)}`;
      const { toggles } = (await ask(address, { method: "GET", headers: { Authorization: token } })) as { toggles: Toggle[] };
      // Only flags that are on are listed.
      const found = toggles.find((toggle) => toggle.name === flag);
      if (!found) return undefined;
      const payload = found.variant?.enabled ? found.variant.payload : undefined;
      if (typeof fallback === "boolean" || !payload) return found.enabled;
      return typeof fallback === "number" ? Number(payload.value) : payload.value;
    },
    stop: () => {},
  };
}
