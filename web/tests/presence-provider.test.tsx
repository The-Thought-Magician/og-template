import { act, cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { Here, PresenceProvider, usePresence } from "@/components/presence";
import type { PresencePlace } from "@/lib/api";
import { listen } from "@/lib/live";
import { config, json, open } from "./server";

vi.mock("@/lib/live", () => ({ listen: vi.fn(() => () => {}) }));

const on = { "GET /api/config": () => json({ ...config, realtime: true }), "POST /api/presence": () => new Response(null, { status: 204 }) };
const message = (over: Record<string, string> = {}) => ({ kind: "presence", id: "u2", name: "Bob", box: "b1", row: "r1", column: "", card: "", editing: "0", time: "t", ...over });

/** Sets or clears the place with two buttons, and shows the others by their row. */
function Probe() {
  const { place } = usePresence();
  return (
    <>
      <button onClick={() => place({ kind: "book", id: "b1", row: "r1" } satisfies PresencePlace)}>Here</button>
      <button onClick={() => place(null)}>Gone</button>
      <Here words={(person) => `row ${person.row}`} />
    </>
  );
}

function renderProbe(routes: Parameters<typeof open>[1] = {}) {
  return open(
    <PresenceProvider scope="b1">
      <Probe />
    </PresenceProvider>,
    { ...on, ...routes },
  );
}

async function listening() {
  await waitFor(() => expect(vi.mocked(listen)).toHaveBeenCalled());
  return vi.mocked(listen).mock.calls[0][0];
}

beforeEach(() => {
  vi.clearAllMocks();
  vi.useFakeTimers({ shouldAdvanceTime: true });
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  Reflect.deleteProperty(document, "visibilityState");
});

test("without live updates nothing is listened to, sent or shown", async () => {
  const clicks = userEvent.setup();
  const calls = open(
    <PresenceProvider scope="b1">
      <Probe />
    </PresenceProvider>,
  );
  await clicks.click(await screen.findByRole("button", { name: "Here" }));
  await act(async () => {
    vi.advanceTimersByTime(4000);
  });
  expect(listen).not.toHaveBeenCalled();
  expect(calls.some((call) => call.route === "POST /api/presence")).toBe(false);
  expect(screen.queryByRole("list", { name: "Who is here" })).not.toBeInTheDocument();
});

test("the place is sent about every two seconds while it is set, and not once it is cleared", async () => {
  const clicks = userEvent.setup();
  const calls = renderProbe();
  await listening();
  await clicks.click(await screen.findByRole("button", { name: "Here" }));
  await act(async () => {
    vi.advanceTimersByTime(2000);
  });
  const sent = () => calls.filter((call) => call.route === "POST /api/presence");
  expect(sent()).toHaveLength(1);
  expect(sent()[0].body).toEqual({ kind: "book", id: "b1", row: "r1" });
  await clicks.click(screen.getByRole("button", { name: "Gone" }));
  await act(async () => {
    vi.advanceTimersByTime(4000);
  });
  expect(sent()).toHaveLength(1);
});

test("nothing is sent while the page is hidden", async () => {
  const clicks = userEvent.setup();
  const calls = renderProbe();
  await listening();
  Object.defineProperty(document, "visibilityState", { configurable: true, value: "hidden" });
  await clicks.click(await screen.findByRole("button", { name: "Here" }));
  await act(async () => {
    vi.advanceTimersByTime(2000);
  });
  expect(calls.some((call) => call.route === "POST /api/presence")).toBe(false);
});

test("a failed send is not shown and the page carries on", async () => {
  const clicks = userEvent.setup();
  renderProbe({ "POST /api/presence": () => json({ detail: "Not found." }, 404) });
  await listening();
  await clicks.click(await screen.findByRole("button", { name: "Here" }));
  await act(async () => {
    vi.advanceTimersByTime(2000);
  });
  expect(screen.getByRole("button", { name: "Here" })).toBeInTheDocument();
});

test("when listening begins, the others who are here stay shown", async () => {
  renderProbe();
  const handlers = await listening();
  act(() => {
    handlers.change(message());
  });
  expect(await screen.findByText("Bob is row r1")).toBeInTheDocument();
  act(() => {
    handlers.ready();
  });
  expect(screen.getByText("Bob is row r1")).toBeInTheDocument();
});

test("the others of this book who are here are shown, and forgotten after 15 seconds", async () => {
  renderProbe();
  const handlers = await listening();
  act(() => {
    handlers.change(message());
  });
  expect(await screen.findByText("Bob is row r1")).toBeInTheDocument();
  expect(screen.getByRole("list", { name: "Who is here" })).toBeVisible();
  await act(async () => {
    vi.advanceTimersByTime(16_000);
  });
  expect(screen.queryByText("Bob is row r1")).not.toBeInTheDocument();
});

test("a person is shown once, and only from this book, and never oneself", async () => {
  renderProbe();
  const handlers = await listening();
  act(() => {
    handlers.change(message());
    handlers.change(message({ row: "r2" }));
    handlers.change(message({ box: "b2", id: "u3", name: "Cy" }));
    handlers.change(message({ id: "u1", name: "Me" }));
    handlers.change(message({ kind: "book", id: "u4", name: "Di" }));
  });
  expect(await screen.findByText("Bob is row r2")).toBeInTheDocument();
  expect(screen.getAllByRole("listitem")).toHaveLength(1);
});
