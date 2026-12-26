import { addElement, addScript, origin, outside, setting, type Settings } from "../platform";
import type { Comments } from ".";

export const PLATFORM = {
  name: "Comentario",
  docs: "https://docs.comentario.app/en/configuration/embedding/",
  tested: "fake",
} as const;

const server = (settings: Settings) => setting(settings, "PUBLIC_COMENTARIO_URL").replace(/\/$/, "");

export function sites(settings: Settings) {
  const source = [origin(server(settings))];
  return { script: source, connect: source, style: source, img: source };
}

export function connect(settings: Settings): Comments {
  const url = server(settings);
  return {
    show: () => ({
      from: outside(url),
      render(element) {
        addElement(element, "comentario-comments");
        addScript(`${url}/comentario.js`, {}, undefined, element);
      },
    }),
  };
}
