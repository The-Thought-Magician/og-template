import { addStyle, setting, type Settings } from "../platform";
import { vector, type Maps } from ".";

export const PLATFORM = {
  name: "Mapbox",
  docs: "https://docs.mapbox.com/mapbox-gl-js/guides/install/",
  tested: "fake",
} as const;

const LIBRARY = "https://api.mapbox.com/mapbox-gl-js/v3.37.0/mapbox-gl";

// From https://docs.mapbox.com/mapbox-gl-js/guides/browsers/
export const sites = () => ({
  script: ["https://api.mapbox.com"],
  style: ["https://api.mapbox.com"],
  connect: ["https://api.mapbox.com", "https://events.mapbox.com"],
  img: ["blob:"],
  worker: ["blob:"],
});

export function connect(settings: Settings): Maps {
  const accessToken = setting(settings, "PUBLIC_MAPBOX_ACCESS_TOKEN", "pk.");
  return vector(`${LIBRARY}.js`, "mapboxgl", () => {
    addStyle(`${LIBRARY}.css`);
    // The library's default style also needs WebAssembly, which our policy refuses.
    return { accessToken, style: "mapbox://styles/mapbox/streets-v12" };
  });
}
