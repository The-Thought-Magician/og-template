/** What every browser platform file in this folder shares. A feature's own interface is in its index.ts. */

export type Settings = Readonly<Record<string, string>>;
export type Directive = "script" | "connect" | "frame" | "img" | "style" | "font" | "worker" | "media";
export type Sites = Partial<Record<Directive, string[]>>;
export type Feature =
  "analytics" | "browser_errors" | "chat_widget" | "captcha" | "video" | "maps" | "flags" | "content" | "scheduling" | "forms" | "comments";

/** What a page shows in one place: the vendor's iframe, or something drawn into an element. */
export type Shown = {
  /** Who the content comes from, when it is not the platform's name. null: our own site. */
  from?: string | null;
} & ({ frame: string; allow?: string } | { render(element: HTMLElement): void | Promise<void | (() => void)> });

export type PlatformFile<T> = {
  PLATFORM: { name: string; docs: string; tested: "live" | "fake" };
  /** Everything outside our own site that this platform may load or call. */
  sites(settings: Settings): Sites;
  connect(settings: Settings): T;
};

/** Loads one platform. Only a chosen platform's file is ever downloaded. */
export async function load<T>(feature: Feature, name: string): Promise<PlatformFile<T>> {
  if (!/^[a-z][a-z0-9_]*$/.test(name) || name === "index") throw new Error(`There is no ${feature} platform called ${name}.`);
  return await import(`./${feature}/${name}.ts`);
}

/** A public setting. `prefix` is the documented start of the public key, so a secret one is refused. */
export function setting(settings: Settings, name: string, prefix = ""): string {
  const value = settings[name];
  if (!value) throw new Error(`Set ${name}.`);
  if (!value.startsWith(prefix)) throw new Error(`${name} must start with ${prefix}.`);
  return value;
}

export function origin(address: string) {
  return new URL(address).origin;
}

/** The host of an address that is not on our own site. */
export function outside(address: string) {
  const url = new URL(address, location.href);
  return url.origin === location.origin ? null : url.host;
}

export function addElement<Added extends HTMLElement>(parent: Element, name: string, attributes: Record<string, string> = {}) {
  const element = document.createElement(name) as Added;
  for (const [attribute, value] of Object.entries(attributes)) element.setAttribute(attribute, value);
  return parent.appendChild(element);
}

/** Adds the vendor's documented script, in the head unless the vendor wants it at the widget's place. */
export function addScript(src: string, attributes: Record<string, string> = {}, onLoad?: () => void, parent: Element = document.head) {
  const element = document.createElement("script");
  element.src = src;
  element.async = true;
  for (const [name, value] of Object.entries(attributes)) element.setAttribute(name, value);
  if (onLoad) element.addEventListener("load", onLoad);
  parent.append(element);
  return element;
}

export function addStyle(href: string) {
  if (!document.head.querySelector(`link[href="${href}"]`)) addElement(document.head, "link", { rel: "stylesheet", href });
}

/** A call to a documented HTTP address. A failure is dropped: tracking must never break a page. */
export function send(url: string, request: { body?: string; headers?: Record<string, string>; method?: "GET" }) {
  fetch(url, { method: "POST", keepalive: true, credentials: "omit", ...request }).catch(() => {});
}

export function sendJson(url: string, body: unknown, headers: Record<string, string> = {}) {
  send(url, { body: JSON.stringify(body), headers: { "Content-Type": "application/json", ...headers } });
}

/** A random id for one visitor, kept in this browser until forgotten. */
export function visitorId(key: string, make: () => string = () => crypto.randomUUID()) {
  let id = localStorage.getItem(key);
  if (!id) {
    id = make();
    localStorage.setItem(key, id);
  }
  return id;
}

/** Removes what a vendor stored, by the names its documentation gives. */
export function removeStored(names: RegExp) {
  for (const storage of [localStorage, sessionStorage]) {
    for (const key of Object.keys(storage)) if (names.test(key)) storage.removeItem(key);
  }
  const parts = location.hostname.split(".");
  // A vendor may have set its cookie on this host or on a parent domain.
  const domains = ["", ...parts.map((_, index) => `; domain=.${parts.slice(index).join(".")}`)];
  for (const cookie of document.cookie.split("; ")) {
    const name = cookie.split("=")[0];
    if (!names.test(name)) continue;
    for (const domain of domains) document.cookie = `${name}=; max-age=0; path=/${domain}`;
  }
}

/** Adds the vendor's documented script and waits for it, for vendors that need no queue before it loads. */
const loading = new Map<string, Promise<void>>();

export function loadScript(src: string, attributes: Record<string, string> = {}) {
  let loaded = loading.get(src);
  if (!loaded) {
    loaded = new Promise<void>((resolve, reject) => {
      addScript(src, attributes, () => resolve()).addEventListener("error", () => {
        // A later try adds the script again.
        loading.delete(src);
        reject(new Error(`Could not load ${new URL(src).host}.`));
      });
    });
    loading.set(src, loaded);
  }
  return loaded;
}
