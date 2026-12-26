import { origin, outside, type Settings } from "../platform";
import type { Forms } from ".";

export const PLATFORM = {
  name: "Formbricks",
  docs: "https://formbricks.com/docs/surveys/link-surveys/embed-surveys",
  tested: "fake",
} as const;

const host = (settings: Settings) => origin(settings.PUBLIC_FORMBRICKS_URL || "https://app.formbricks.com");

export const sites = (settings: Settings) => ({ frame: [host(settings)] });

export function connect(settings: Settings): Forms {
  const instance = host(settings);
  return { show: (id) => ({ frame: `${instance}/s/${encodeURIComponent(id)}?embed=true`, from: outside(instance) }) };
}
