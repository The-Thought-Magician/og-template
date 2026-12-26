import { addScript, setting, type Settings } from "../platform";
import type { Comments } from ".";

export const PLATFORM = {
  name: "giscus",
  docs: "https://giscus.app/",
  tested: "fake",
} as const;

export const sites = () => ({
  script: ["https://giscus.app"],
  frame: ["https://giscus.app"],
  style: ["https://giscus.app"],
});

export function connect(settings: Settings): Comments {
  const attributes = {
    "data-repo": setting(settings, "PUBLIC_GISCUS_REPO"),
    "data-repo-id": setting(settings, "PUBLIC_GISCUS_REPO_ID"),
    "data-category": setting(settings, "PUBLIC_GISCUS_CATEGORY"),
    "data-category-id": setting(settings, "PUBLIC_GISCUS_CATEGORY_ID"),
    "data-mapping": "pathname",
    "data-theme": "preferred_color_scheme",
    crossorigin: "anonymous",
  };
  // giscus matches the discussion by the address of the page, so it needs no id.
  return { show: () => ({ render: (element) => void addScript("https://giscus.app/client.js", attributes, undefined, element) }) };
}
