import { addElement, loadScript, setting, type Settings } from "../platform";
import type { Video } from ".";

export const PLATFORM = {
  name: "Dailymotion",
  docs: "https://developers.dailymotion.com/docs/player-library-script.md",
  tested: "fake",
} as const;

export const sites = () => ({
  script: ["https://geo.dailymotion.com"],
  frame: ["https://geo.dailymotion.com"],
});

type Dailymotion = { createPlayer(container: string, options: { video: string }): Promise<unknown> };

export function connect(settings: Settings): Video {
  const player = encodeURIComponent(setting(settings, "PUBLIC_DAILYMOTION_PLAYER_ID"));
  return {
    show: (id) => ({
      async render(element) {
        const container = addElement(element, "div", { id: `dailymotion-${crypto.randomUUID()}` });
        await loadScript(`https://geo.dailymotion.com/libs/player/${player}.js`);
        await (window as unknown as { dailymotion: Dailymotion }).dailymotion.createPlayer(container.id, { video: id });
      },
    }),
  };
}
