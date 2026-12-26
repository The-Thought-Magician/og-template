import { setting, type Settings } from "../platform";
import { framed, type Video } from ".";

export const PLATFORM = {
  name: "Brightcove",
  docs: "https://player.support.brightcove.com/publish/choosing-correct-embed-code.html",
  tested: "fake",
} as const;

export const sites = () => ({ frame: ["https://players.brightcove.net"] });

export function connect(settings: Settings): Video {
  const account = encodeURIComponent(setting(settings, "PUBLIC_BRIGHTCOVE_ACCOUNT_ID"));
  const player = encodeURIComponent(setting(settings, "PUBLIC_BRIGHTCOVE_PLAYER_ID"));
  return { show: (id) => framed(`https://players.brightcove.net/${account}/${player}_default/index.html?videoId=${encodeURIComponent(id)}`) };
}
