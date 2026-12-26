import { setting, type Settings } from "../platform";
import { leaflet, type Maps } from ".";

export const PLATFORM = {
  name: "LocationIQ",
  docs: "https://docs.locationiq.com/docs/maps",
  tested: "fake",
} as const;

export const sites = () => ({ img: ["https://*.locationiq.com"] });

export function connect(settings: Settings): Maps {
  const key = encodeURIComponent(setting(settings, "PUBLIC_LOCATIONIQ_ACCESS_TOKEN"));
  return leaflet(
    `https://{s}-tiles.locationiq.com/v3/streets/r/{z}/{x}/{y}.png?key=${key}`,
    '<a href="https://locationiq.com">&copy; LocationIQ</a> &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    { subdomains: "abc" },
  );
}
