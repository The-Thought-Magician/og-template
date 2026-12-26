import { addElement, loadScript, setting, type Settings } from "../platform";
import type { Forms } from ".";

export const PLATFORM = {
  name: "HubSpot",
  docs: "https://developers.hubspot.com/docs/cms/start-building/features/forms/legacy-forms",
  tested: "fake",
} as const;

export const sites = () => ({
  script: ["https://js.hsforms.net"],
  connect: ["https://*.hsforms.com", "https://*.hsforms.net"],
  frame: ["https://*.hsforms.com", "https://*.hsforms.net"],
  img: ["https://*.hsforms.com", "https://*.hsforms.net"],
});

type Hbspt = { forms: { create(options: { region: string; portalId: string; formId: string; target: string }): void } };

export function connect(settings: Settings): Forms {
  const portalId = setting(settings, "PUBLIC_HUBSPOT_PORTAL_ID");
  // "na1" or "eu1".
  const region = settings.PUBLIC_HUBSPOT_REGION || "na1";
  return {
    show: (formId) => ({
      async render(element) {
        const target = addElement(element, "div", { id: `hubspot-${crypto.randomUUID()}` });
        await loadScript("https://js.hsforms.net/forms/embed/v2.js");
        (window as unknown as { hbspt: Hbspt }).hbspt.forms.create({ region, portalId, formId, target: `#${target.id}` });
      },
    }),
  };
}
