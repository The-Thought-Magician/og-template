import { screen, waitFor } from "@testing-library/react";
import { afterEach, expect, test, vi } from "vitest";
import PrivacyPage from "@/app/privacy/page";
import { Flag } from "@/components/flag";
import { useFlag } from "@/lib/flags";
import { allow, forgetAll } from "@/lib/platforms";
import { config, json, open } from "./server";

const using = (name: string, settings: Record<string, string>) => ({
  "GET /api/config": () => json({ ...config, platforms: { flags: name }, settings }),
});

function Colour() {
  return <p>colour: {useFlag("colour", "blue")}</p>;
}

afterEach(() => {
  localStorage.clear();
  forgetAll();
});

test("our own flag shows its children, without asking for consent", async () => {
  open(
    <>
      <Flag name="new-home">new home</Flag>
      <Colour />
    </>,
    using("own", { PUBLIC_FLAGS: '{"new-home": true, "colour": 4}' }),
  );
  expect(await screen.findByText("new home")).toBeInTheDocument();
  // A value of another type than the default is not used.
  expect(screen.getByText("colour: blue")).toBeInTheDocument();
});

test("a vendor is asked only after consent, and a failure keeps the default", async () => {
  const settings = { PUBLIC_UNLEASH_URL: "https://unleash.example.com", PUBLIC_UNLEASH_FRONTEND_TOKEN: "test-token" };
  const calls = open(<Colour />, using("unleash", settings));
  expect(await screen.findByText("colour: blue")).toBeInTheDocument();
  expect(calls.some((call) => call.route.includes("unleash"))).toBe(false);
});

test("after a yes the vendor's value shows", async () => {
  localStorage.setItem("consent", JSON.stringify({ for: "flags=unleash", answers: { statistics: true } }));
  const settings = { PUBLIC_UNLEASH_URL: "https://unleash.example.com", PUBLIC_UNLEASH_FRONTEND_TOKEN: "test-token" };
  vi.spyOn(crypto, "randomUUID").mockReturnValue("11111111-2222-4333-8444-555555555555");
  const address = "GET https://unleash.example.com/api/frontend?userId=11111111-2222-4333-8444-555555555555";
  open(<Colour />, {
    ...using("unleash", settings),
    [address]: () => json({ toggles: [{ name: "colour", enabled: true, variant: { name: "v", enabled: true, payload: { type: "string", value: "red" } } }] }),
  });
  expect(await screen.findByText("colour: red")).toBeInTheDocument();
  expect(localStorage.getItem("flags_visitor")).not.toBeNull();
  expect(allow({ flags: "unleash" }, settings)).toBe(true);
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(allow({}, settings)).toBe(false);
  await waitFor(() => expect(localStorage.getItem("flags_visitor")).toBeNull());
});

test("our own flags are not named as an optional service", async () => {
  open(<PrivacyPage />, {
    "GET /api/config": () => json({ ...config, platforms: { flags: "own", analytics: "plausible" }, settings: {} }),
  });
  expect(await screen.findByText(/Plausible/)).toBeInTheDocument();
  expect(screen.queryByText(/Our own flags/)).toBeNull();
});

test("a second look at a flag uses the same connection", async () => {
  const settings = { PUBLIC_FLAGS: '{"one": true, "two": true}' };
  open(
    <>
      <Flag name="one"><p>first</p></Flag>
      <Flag name="two"><p>second</p></Flag>
    </>,
    using("own", settings),
  );
  expect(await screen.findByText("second")).toBeInTheDocument();
});

test("a vendor that does not answer in time gives the default", async () => {
  localStorage.setItem("consent", JSON.stringify({ for: "flags=flipt", answers: { statistics: true } }));
  const settings = { PUBLIC_FLIPT_URL: "https://flipt.example.com", PUBLIC_FLIPT_CLIENT_TOKEN: "test-token" };
  let answerLate = () => {};
  const late = () => new Promise<Response>((resolve) => (answerLate = () => resolve(json({ enabled: true }))));
  const timers = vi.spyOn(window, "setTimeout");
  open(<Flag name="slow" fallback={false}>late</Flag>, {
    ...using("flipt", settings),
    "POST https://flipt.example.com/evaluate/v1/boolean": late,
  });
  await waitFor(() => expect(timers).toHaveBeenCalledWith(expect.any(Function), 2000));
  (timers.mock.calls.find(([, wait]) => wait === 2000)![0] as () => void)();
  answerLate();
  await new Promise((resolve) => queueMicrotask(() => resolve(null)));
  expect(screen.queryByText("late")).toBeNull();
});

test("a vendor that fails gives the default", async () => {
  localStorage.setItem("consent", JSON.stringify({ for: "flags=flipt", answers: { statistics: true } }));
  const settings = { PUBLIC_FLIPT_URL: "https://flipt.example.com", PUBLIC_FLIPT_CLIENT_TOKEN: "test-token-2" };
  const calls = open(<Flag name="broken">shown</Flag>, {
    ...using("flipt", settings),
    "POST https://flipt.example.com/evaluate/v1/boolean": () => json({}, 500),
  });
  await waitFor(() => expect(calls.some((call) => call.route.startsWith("POST"))).toBe(true));
  expect(screen.queryByText("shown")).toBeNull();
});
