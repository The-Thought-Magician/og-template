import { act, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, expect, test, vi } from "vitest";
import Privacy from "@/app/privacy/page";
import { Consent, PrivacyLink } from "@/components/consent";
import { Platforms } from "@/components/platforms";
import { forgetVisitor, track } from "@/lib/platforms";
import { url } from "./navigation";
import { config, json, open, signedOut } from "./server";

const platforms = { analytics: "plausible", browser_errors: "rollbar", chat_widget: "crisp", captcha: "turnstile" };
const settings = { PUBLIC_PLAUSIBLE_DOMAIN: "app.test", PUBLIC_ROLLBAR_CLIENT_TOKEN: "test-token", PUBLIC_CRISP_WEBSITE_ID: "test-site" };
const reload = vi.fn();
let outside: { url: string; body: unknown }[];

type Crisp = { $crisp?: unknown[] };

beforeEach(() => {
  localStorage.clear();
  document.head.innerHTML = "";
  delete (window as unknown as Crisp).$crisp;
  outside = [];
  vi.stubGlobal("location", { origin: "http://localhost:3000", pathname: "/", hostname: "localhost", reload });
});

/** Opens the app with these platforms chosen. Calls that leave our site are kept in `outside`. */
function start(chosen: Record<string, string> = platforms, more: Record<string, string> = {}, shown?: React.ReactNode) {
  const page = shown ?? (
    <>
      <Consent />
      <Platforms />
      <Privacy />
    </>
  );
  const view = open(page, {
    "GET /api/auth/me": signedOut,
    "GET /api/config": () => json({ ...config, platforms: chosen, settings: { ...settings, ...more } }),
  });
  const ours = fetch;
  vi.stubGlobal("fetch", async (path: string, init: RequestInit) => {
    if (path.startsWith("/")) return ours(path, init);
    outside.push({ url: path, body: init.body && JSON.parse(init.body as string) });
    return new Response();
  });
  return view;
}

const banner = () => screen.queryByRole("region", { name: "Privacy choices" });
const scripts = () => [...document.head.querySelectorAll("script")].map((script) => script.src);
const fail = (message: string) => act(async () => void window.dispatchEvent(new ErrorEvent("error", { error: new Error(message) })));
const settle = () => act(() => new Promise((resolve) => setTimeout(resolve, 20)));
const choose = async (name: string) => userEvent.click(await screen.findByRole("button", { name }));
const box = (name: RegExp) => screen.getByRole("checkbox", { name });

test("before an answer nothing optional loads and no request leaves", async () => {
  const listen = vi.spyOn(window, "addEventListener");
  start();
  await screen.findByRole("region", { name: "Privacy choices" });
  // The banner can be seen a moment before the app listens for errors.
  await waitFor(() => expect(listen).toHaveBeenCalledWith("error", expect.any(Function)));
  listen.mockRestore();
  track("signed_up");
  await fail("early");
  await settle();
  expect(scripts()).toEqual([]);
  expect(outside).toEqual([]);
});

test("a no is one click, is kept, and loads nothing", async () => {
  start();
  await choose("Refuse all");
  await settle();
  expect(banner()).toBeNull();
  expect(scripts()).toEqual([]);
  expect(outside).toEqual([]);
  expect(reload).not.toHaveBeenCalled();
});

test("a yes starts the platforms, then each page, event and error is sent", async () => {
  url.pathname = "/files";
  start();
  await choose("Allow all");
  await waitFor(() => expect(outside).toHaveLength(1));
  expect(outside[0].body).toMatchObject({ name: "pageview", url: "http://localhost:3000/files" });
  expect(scripts()).toEqual(["https://client.crisp.chat/l.js"]);
  track("signed_up", { method: "email" });
  forgetVisitor();
  await fail("boom");
  await act(async () => void window.dispatchEvent(Object.assign(new Event("unhandledrejection"), { reason: "later" })));
  expect(outside.map(({ url }) => new URL(url).host)).toEqual(["plausible.io", "plausible.io", "api.rollbar.com", "api.rollbar.com"]);
});

test("sends a page view on each client side navigation", async () => {
  function Navigating() {
    const [times, setTimes] = useState(0);
    return (
      <>
        <button onClick={() => setTimes(times + 1)}>Go</button>
        <Consent />
        <Platforms />
      </>
    );
  }
  start({ analytics: "plausible" }, {}, <Navigating />);
  await choose("Allow all");
  await waitFor(() => expect(outside).toHaveLength(1));
  await choose("Go");
  url.pathname = "/account";
  await choose("Go");
  await waitFor(() => expect(outside).toHaveLength(2));
  expect(outside[1].body).toMatchObject({ url: "http://localhost:3000/account" });
});

test("reports at most ten errors of one page", async () => {
  start({ browser_errors: "rollbar" });
  await choose("Allow all");
  await settle();
  for (let i = 0; i < 12; i++) await fail(`boom ${i}`);
  expect(outside).toHaveLength(10);
});

test("taking a yes back stops the platform, removes what it stored and reloads", async () => {
  start();
  await choose("Allow all");
  await settle();
  localStorage.setItem("crisp-client-x", "1");
  await userEvent.click(box(/Help chat/));
  await choose("Save");
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
  expect((window as unknown as Crisp).$crisp).toContainEqual(["do", "session:reset"]);
  expect(localStorage.getItem("crisp-client-x")).toBeNull();
});

test("a choice made in another tab counts here too", async () => {
  start({ analytics: "plausible" });
  await choose("Allow all");
  await settle();
  localStorage.setItem("consent", JSON.stringify({ for: "analytics=plausible", answers: {} }));
  await act(async () => void window.dispatchEvent(new StorageEvent("storage", { key: "consent" })));
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
});

test("one kind alone can be allowed", async () => {
  start();
  await screen.findByRole("button", { name: "Save" });
  await userEvent.click(box(/Help chat/));
  await choose("Save");
  await waitFor(() => expect(scripts()).toEqual(["https://client.crisp.chat/l.js"]));
  expect(screen.getByRole("status")).toHaveTextContent("Your choice is saved.");
  expect(outside).toEqual([]);
});

test("asks again when another platform is chosen", async () => {
  localStorage.setItem("consent", JSON.stringify({ for: "analytics=fathom", answers: { statistics: true } }));
  start();
  await screen.findByRole("region", { name: "Privacy choices" });
  await settle();
  expect(outside).toEqual([]);
});

test.each(["not json", "null"])("treats a stored %j as no answer", async (stored) => {
  localStorage.setItem("consent", stored);
  start();
  expect(await screen.findByRole("region", { name: "Privacy choices" })).toBeInTheDocument();
});

test("works for the visit when the browser refuses storage", async () => {
  vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
    throw new Error("denied");
  });
  vi.spyOn(Storage.prototype, "setItem").mockImplementation(() => {
    throw new Error("denied");
  });
  start({ analytics: "plausible" });
  await choose("Allow all");
  await waitFor(() => expect(outside).toHaveLength(1));
  expect(banner()).toBeNull();
});

test("Global Privacy Control counts as a no", async () => {
  vi.stubGlobal("navigator", { userAgent: "test", language: "en", globalPrivacyControl: true });
  localStorage.setItem("consent", JSON.stringify({ for: "analytics=plausible", answers: { statistics: true } }));
  start({ analytics: "plausible" });
  await screen.findByText(/Global Privacy Control/);
  await settle();
  expect(banner()).toBeNull();
  expect(box(/Statistics/)).toBeDisabled();
  expect(box(/Statistics/)).not.toBeChecked();
  expect(outside).toEqual([]);
});

test("there is no banner when no optional platform is chosen", async () => {
  start({ captcha: "turnstile" });
  expect(await screen.findByText("This site uses no optional services.")).toBeInTheDocument();
  expect(banner()).toBeNull();
  expect(screen.queryByRole("checkbox")).toBeNull();
});

test("the choices page names the services of each kind", async () => {
  start();
  expect(await screen.findByText("Plausible, Rollbar")).toBeInTheDocument();
  expect(screen.getByText("Crisp")).toBeInTheDocument();
  expect(screen.getByText("Cloudflare Turnstile")).toBeInTheDocument();
  expect(screen.getByText("Nothing uses this now.")).toBeInTheDocument();
  expect(box(/Needed/)).toBeChecked();
  expect(box(/Needed/)).toBeDisabled();
});

test("a platform that cannot start is left out and named", async () => {
  const error = vi.spyOn(console, "error").mockImplementation(() => {});
  start({ analytics: "posthog", chat_widget: "nobody" }, { PUBLIC_POSTHOG_KEY: "phx_test-key" });
  await choose("Allow all");
  await settle();
  expect(error).toHaveBeenCalledWith("PUBLIC_POSTHOG_KEY must start with phc_.");
  expect(outside).toEqual([]);
});

test("a service that cannot be loaded is named by its key on the choices page", async () => {
  start({ captcha: "turnstile", chat_widget: "nobody" });
  expect(await screen.findByText("nobody")).toBeInTheDocument();
  expect(screen.getByText("Cloudflare Turnstile")).toBeInTheDocument();
});

test("our own flags are not named as an optional service", async () => {
  start({ analytics: "plausible", captcha: "turnstile", flags: "own" });
  expect(await screen.findByText("Plausible")).toBeInTheDocument();
  expect(screen.queryByText("own")).toBeNull();
});

test.each([
  [{ analytics: "plausible" }, 1],
  [{ captcha: "turnstile" }, 0],
])("with %o, the footer links to the choices %i times", async (chosen, links) => {
  start(chosen, {}, <><PrivacyLink /><p>Shown</p></>);
  await screen.findByText("Shown");
  expect(screen.queryAllByRole("link", { name: "Privacy choices" })).toHaveLength(links);
});

test("reports an error event that carries only words", async () => {
  start({ browser_errors: "rollbar" });
  await choose("Allow all");
  await settle();
  await act(async () => void window.dispatchEvent(new ErrorEvent("error", { message: "Script error." })));
  expect(JSON.stringify(outside[0].body)).toContain("Script error.");
});

test("taking back statistics stops both of its platforms", async () => {
  start({ analytics: "mixpanel", browser_errors: "rollbar" }, { PUBLIC_MIXPANEL_TOKEN: "test-token" });
  await choose("Allow all");
  await waitFor(() => expect(outside).toHaveLength(1));
  expect(localStorage.getItem("mixpanel_id")).not.toBeNull();
  await userEvent.click(box(/Statistics/));
  await choose("Save");
  await waitFor(() => expect(reload).toHaveBeenCalledOnce());
  expect(localStorage.getItem("mixpanel_id")).toBeNull();
  await fail("after");
  track("after");
  expect(outside).toHaveLength(1);
});
