/** The Content-Security-Policy: our own site, the storage and live updates, and what the chosen platforms declare. */
import { load, type Directive, type Feature, type Settings } from "@/platforms/platform";

export type Chosen = { platforms: Record<string, string>; settings: Settings; connect_sites: string[] };

// A source that could end the directive or allow everything is refused.
const SOURCE = /^(blob:|(https?|wss?):\/\/(\*\.)?[a-z0-9.-]+(:\d+)?(\/[a-z0-9./_-]*)?)$/i;

export async function policy(chosen: Chosen, development: boolean) {
  const directives: Record<string, string[]> = {
    "default-src": ["'self'"],
    // Next.js writes its page data as inline scripts. A nonce would make every page dynamic.
    // React uses eval in development only.
    "script-src": ["'self'", "'unsafe-inline'", ...(development ? ["'unsafe-eval'"] : [])],
    "style-src": ["'self'", "'unsafe-inline'"],
    "img-src": ["'self'", "data:", "blob:"],
    "font-src": ["'self'", "data:"],
    "connect-src": ["'self'"],
    "frame-src": ["'self'"],
    "worker-src": ["'self'"],
    "media-src": ["'self'"],
    "object-src": ["'none'"],
    "base-uri": ["'self'"],
    "form-action": ["'self'"],
    "frame-ancestors": ["'none'"],
  };
  const add = (directive: Directive, sources: string[]) => {
    const list = directives[`${directive}-src`];
    for (const source of sources) {
      if (!SOURCE.test(source)) console.error(`Not a site: ${JSON.stringify(source)}`);
      else if (!list.includes(source)) list.push(source);
    }
  };
  for (const [feature, name] of Object.entries(chosen.platforms)) {
    try {
      const sites = (await load(feature as Feature, name)).sites(chosen.settings);
      for (const [directive, sources] of Object.entries(sites)) add(directive as Directive, sources);
    } catch (error) {
      console.error((error as Error).message);
    }
  }
  add("connect", chosen.connect_sites);
  return Object.entries(directives)
    .map(([name, sources]) => [name, ...sources].join(" "))
    .join("; ");
}
