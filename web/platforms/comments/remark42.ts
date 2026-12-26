import { addElement, addScript, origin, outside, setting, type Settings } from "../platform";
import type { Comments } from ".";

export const PLATFORM = {
  name: "Remark42",
  docs: "https://remark42.com/docs/configuration/frontend/",
  tested: "fake",
} as const;

const server = (settings: Settings) => setting(settings, "PUBLIC_REMARK42_URL").replace(/\/$/, "");

export function sites(settings: Settings) {
  const source = [origin(server(settings))];
  return { script: source, frame: source, connect: source };
}

export function connect(settings: Settings): Comments {
  const host = server(settings);
  const site_id = setting(settings, "PUBLIC_REMARK42_SITE_ID");
  return {
    show: () => ({
      from: outside(host),
      render(element) {
        addElement(element, "div", { id: "remark42" });
        const config = { host, site_id, url: location.origin + location.pathname, components: ["embed"] };
        (window as unknown as { remark_config: typeof config }).remark_config = config;
        addScript(`${host}/web/embed.mjs`, { type: "module" }, undefined, element);
      },
    }),
  };
}
