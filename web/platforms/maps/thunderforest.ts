import { setting, type Settings } from "../platform";
import { leaflet, type Maps } from ".";

export const PLATFORM = {
  name: "Thunderforest",
  docs: "https://www.thunderforest.com/docs/map-tiles-api/",
  tested: "fake",
} as const;

export const sites = () => ({ img: ["https://api.thunderforest.com"] });

export function connect(settings: Settings): Maps {
  const key = encodeURIComponent(setting(settings, "PUBLIC_THUNDERFOREST_API_KEY"));
  return leaflet(
    `https://api.thunderforest.com/transport/{z}/{x}/{y}{r}.png?apikey=${key}`,
    'Maps &copy; <a href="https://www.thunderforest.com">Thunderforest</a>, Data &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
  );
}
