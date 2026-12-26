import { addElement, addScript, setting, type Settings } from "../platform";
import type { Comments } from ".";

export const PLATFORM = {
  name: "FastComments",
  docs: "https://docs.fastcomments.com/guide-installation.html",
  tested: "fake",
} as const;

export const sites = () => ({
  script: ["https://cdn.fastcomments.com"],
  frame: ["https://fastcomments.com"],
});

export function connect(settings: Settings): Comments {
  const tenantId = setting(settings, "PUBLIC_FASTCOMMENTS_TENANT_ID");
  return {
    show: (urlId) => ({
      render(element) {
        const target = `fastcomments-${crypto.randomUUID()}`;
        addElement(element, "div", { id: target });
        const config = { target: `#${target}`, tenantId, urlId, url: location.origin + location.pathname };
        (window as unknown as { fcConfigs: object[] }).fcConfigs = [config];
        addScript("https://cdn.fastcomments.com/js/embed-v2-async.min.js", {}, undefined, element);
      },
    }),
  };
}
