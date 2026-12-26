import { origin, outside, setting, type Settings } from "../platform";
import { leaflet, type Maps } from ".";

export const PLATFORM = {
  name: "Our own map",
  docs: "https://leafletjs.com/reference.html",
  tested: "live",
} as const;

/** A tile address such as https://tile.openstreetmap.org/{z}/{x}/{y}.png. Its provider's terms apply. */
const tiles = (settings: Settings) => setting(settings, "PUBLIC_MAP_TILE_URL");

// Leaflet puts a letter in place of {s}, which the policy covers with "*".
const source = (settings: Settings) => origin(tiles(settings).replace("{s}", "s")).replace("//s.", "//*.");

export const sites = (settings: Settings) => ({ img: [source(settings)] });

export function connect(settings: Settings): Maps {
  const address = tiles(settings);
  return { ...leaflet(address, setting(settings, "PUBLIC_MAP_ATTRIBUTION")), from: outside(address.replace("{s}", "a")) };
}
