import { addScript, setting, type Settings } from "../platform";
import type { Comments } from ".";

export const PLATFORM = {
  name: "utterances",
  docs: "https://raw.githubusercontent.com/utterance/utterances/master/src/configuration-component.ts",
  tested: "fake",
} as const;

export const sites = () => ({
  script: ["https://utteranc.es"],
  frame: ["https://utteranc.es"],
});

export function connect(settings: Settings): Comments {
  const repo = setting(settings, "PUBLIC_UTTERANCES_REPO");
  return {
    show: (id) => ({
      render: (element) => void addScript("https://utteranc.es/client.js", { repo, "issue-term": id, crossorigin: "anonymous" }, undefined, element),
    }),
  };
}
