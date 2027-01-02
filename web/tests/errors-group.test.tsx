import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import ErrorGroupPage from "@/app/errors/[id]/page";
import { router } from "./navigation";
import { Boundary, json, notFoundDigest, open } from "./server";

const group = { id: "i1", title: "ValueError: bad", kind: "exception", culprit: "app/x.py in f", level: "error", status: "open", count: 2, first_seen: "2026-12-29T08:00:00Z", last_seen: "2026-12-30T08:00:00Z", last_release: "1.2.0" };
const event = {
  id: "e1",
  event_id: "a".repeat(32),
  occurred_at: "2026-12-30T08:00:00Z",
  received_at: "2026-12-30T08:00:00Z",
  level: "error",
  release: "1.2.0",
  environment: "production",
  message: "",
  data: {
    exception: {
      type: "ValueError",
      value: "bad input",
      frames: [
        { filename: "app/x.py", lineno: 12, function: "f", in_app: true },
        { module: "lib.y", function: "g", in_app: false },
      ],
    },
    tags: { route: "/checkout", browser: "Firefox" },
  },
};
const route = "GET /api/errors/groups/i1";
const change = "PATCH /api/errors/groups/i1";
const remove = "DELETE /api/errors/groups/i1";
const show = () => json({ group, events: [event] });

beforeEach(() => vi.clearAllMocks());
afterEach(() => vi.restoreAllMocks());

test("the page shows the error, where it is, and its recent events", async () => {
  open(<ErrorGroupPage />, { [route]: show });
  expect(await screen.findByRole("heading", { name: "ValueError: bad", level: 1 })).toBeInTheDocument();
  expect(screen.getByText(/^exception · error · 2 events/)).toHaveTextContent("release 1.2.0");
  expect(screen.getByText("Where: app/x.py in f")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Recent events" })).toBeInTheDocument();
  expect(screen.getByText("ValueError: bad input")).toBeInTheDocument();
  expect(screen.getByText(/· error · production/)).toBeInTheDocument();
  expect(screen.getByText("app/x.py:12 f")).toBeInTheDocument();
  expect(screen.getByText("lib.y g")).toBeInTheDocument();
  expect(screen.getByText("route=/checkout · browser=Firefox")).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Back to errors" })).toHaveAttribute("href", "/errors");
});

test("an error that is not there shows the not-found page", async () => {
  open(
    <Boundary>
      <ErrorGroupPage />
    </Boundary>,
    { [route]: () => json({ detail: "No error group has that number." }, 404) },
  );
  expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
});

test("a failed load shows the reason", async () => {
  open(<ErrorGroupPage />, { [route]: () => json({ detail: "Try again later." }, 500) });
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again later.");
});

test("the page says it is loading until the error comes", async () => {
  open(<ErrorGroupPage />, { [route]: () => new Promise<Response>(() => {}) });
  expect(await screen.findByRole("status")).toHaveTextContent("Loading");
});

test("a status button changes the status and shows which one is on", async () => {
  const user = userEvent.setup();
  const calls = open(<ErrorGroupPage />, { [route]: show, [change]: () => json({ ...group, status: "resolved" }) });
  await user.click(await screen.findByRole("button", { name: "Resolved" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Resolved" })).toHaveAttribute("aria-pressed", "true"));
  expect(screen.getByRole("button", { name: "Open" })).toHaveAttribute("aria-pressed", "false");
  expect(calls).toContainEqual(expect.objectContaining({ route: change, body: { status: "resolved" } }));
});

test("a status that is not saved says why, and the old one stays on", async () => {
  const user = userEvent.setup();
  open(<ErrorGroupPage />, { [route]: show, [change]: () => json({ detail: "Could not save." }, 500) });
  await user.click(await screen.findByRole("button", { name: "Ignored" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not save.");
  expect(screen.getByRole("button", { name: "Open" })).toHaveAttribute("aria-pressed", "true");
});

test("delete asks first, and a no keeps the error", async () => {
  const user = userEvent.setup();
  const ask = vi.spyOn(window, "confirm").mockReturnValue(false);
  const calls = open(<ErrorGroupPage />, { [route]: show, [remove]: () => new Response(null, { status: 204 }) });
  await user.click(await screen.findByRole("button", { name: "Delete" }));
  expect(ask).toHaveBeenCalledWith("Delete this error and its events?");
  expect(calls.some((call) => call.route === remove)).toBe(false);
  expect(router.push).not.toHaveBeenCalled();
});

test("delete yes removes the error and goes back to the list", async () => {
  const user = userEvent.setup();
  vi.spyOn(window, "confirm").mockReturnValue(true);
  const calls = open(<ErrorGroupPage />, { [route]: show, [remove]: () => new Response(null, { status: 204 }) });
  await user.click(await screen.findByRole("button", { name: "Delete" }));
  await waitFor(() => expect(router.push).toHaveBeenCalledWith("/errors"));
  expect(calls).toContainEqual(expect.objectContaining({ route: remove }));
});

test("a delete that fails says why and stays on the error", async () => {
  const user = userEvent.setup();
  vi.spyOn(window, "confirm").mockReturnValue(true);
  open(<ErrorGroupPage />, { [route]: show, [remove]: () => json({ detail: "Could not delete." }, 500) });
  await user.click(await screen.findByRole("button", { name: "Delete" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not delete.");
  expect(router.push).not.toHaveBeenCalled();
});

test("an event with only a message shows it, and a group with no place or release shows neither", async () => {
  const plain = { ...event, id: "e2", message: "Plain message", environment: null, data: {} };
  open(<ErrorGroupPage />, { [route]: () => json({ group: { ...group, culprit: "", last_release: null }, events: [plain] }) });
  expect(await screen.findByText("Plain message")).toBeInTheDocument();
  expect(screen.queryByText(/^Where:/)).toBeNull();
  expect(screen.queryByText(/release 1.2.0/)).toBeNull();
  expect(screen.queryByText(/production/)).toBeNull();
});

test("frames with no name, and events with no frame or tag, show what they have", async () => {
  const odd = {
    ...event,
    id: "e3",
    message: "",
    data: { exception: { type: "Odd", value: "", frames: [{ function: "h", in_app: false }, { filename: "z.py" }] } },
  };
  const bare = { ...event, id: "e4", message: "", data: { exception: { type: "Timeout", value: "slow", frames: [] } } };
  open(<ErrorGroupPage />, { [route]: () => json({ group, events: [odd, bare] }) });
  expect(await screen.findByText("? h")).toBeInTheDocument();
  expect(screen.getByText("z.py")).toBeInTheDocument();
  expect(screen.getByText("Timeout: slow")).toBeInTheDocument();
  expect(screen.queryByText(/route=/)).toBeNull();
});

test("a message event with no exception shows its message and the frames of its own stack", async () => {
  const msg = { ...event, id: "e5", message: "Cache is cold", data: { frames: [{ filename: "app/cache.py", function: "warm", in_app: true }] } };
  open(<ErrorGroupPage />, { [route]: () => json({ group, events: [msg] }) });
  expect(await screen.findByText("Cache is cold")).toBeInTheDocument();
  expect(screen.getByText("app/cache.py warm")).toBeInTheDocument();
  expect(screen.queryByText(/^message:/)).toBeNull();
});

test("a group with one event says 1 event, not 1 events", async () => {
  open(<ErrorGroupPage />, { [route]: () => json({ group: { ...group, count: 1 }, events: [event] }) });
  expect(await screen.findByText(/· 1 event · first/)).toBeInTheDocument();
});
