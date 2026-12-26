import { addStyle, setting, type Settings } from "../platform";
import { vector, type Maps } from ".";

export const PLATFORM = {
  name: "MapTiler",
  docs: "https://raw.githubusercontent.com/maptiler/maptiler-sdk-js/main/README.md",
  tested: "fake",
} as const;

const LIBRARY = "https://cdn.maptiler.com/maptiler-sdk-js/v5.1.0/maptiler-sdk";

export const sites = () => ({
  script: ["https://cdn.maptiler.com"],
  style: ["https://cdn.maptiler.com"],
  connect: ["https://api.maptiler.com", "https://cdn.maptiler.com"],
  img: ["https://api.maptiler.com", "blob:"],
  worker: ["blob:", "https://cdn.maptiler.com"],
});

type Sdk = { config: { apiKey: string }; MapStyle: { STREETS: unknown } };

export function connect(settings: Settings): Maps {
  const apiKey = setting(settings, "PUBLIC_MAPTILER_API_KEY");
  return vector(`${LIBRARY}.umd.min.js`, "maptilersdk", (library) => {
    addStyle(`${LIBRARY}.css`);
    const sdk = library as unknown as Sdk;
    sdk.config.apiKey = apiKey;
    return { style: sdk.MapStyle.STREETS };
  });
}
