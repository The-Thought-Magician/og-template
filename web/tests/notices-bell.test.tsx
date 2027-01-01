import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { Header } from "@/components/header";
import { Bell } from "@/components/notices/bell";
import type { AutomationNotice } from "@/lib/api";
import { config, json, open } from "./server";

const unread: AutomationNotice = { id: "n1", team_id: "t1", text: "Your automation Welcome was turned off.", read_at: null, created_at: "2026-12-31T10:00:00Z" };
const read: AutomationNotice = { id: "n2", team_id: "t1", text: "Old notice.", read_at: "2026-12-30T10:00:00Z", created_at: "2026-12-30T09:00:00Z" };

test("the bell says how many notices are unread, and lists them", async () => {
  open(<Bell />, { "GET /api/notices": () => json([unread, read]) });
  const bell = await screen.findByRole("button", { name: /Notices/ });
  await waitFor(() => expect(bell).toHaveTextContent("Notices 1 unread"));
  await userEvent.click(bell);
  const panel = within(screen.getByRole("dialog", { name: "Notices" }));
  expect(panel.getByText("Your automation Welcome was turned off.")).toBeInTheDocument();
  expect(panel.getByText("Old notice.")).toBeInTheDocument();
  expect(panel.getByText(/Unread/)).toBeInTheDocument();
  expect(panel.getAllByRole("button", { name: "Mark as read" })).toHaveLength(1);
});

test("marking a notice as read sends it and reads the list again", async () => {
  const calls = open(<Bell />, {
    "GET /api/notices": [() => json([unread]), () => json([unread]), () => json([{ ...unread, read_at: "2026-12-31T11:00:00Z" }])],
    "POST /api/notices/n1/read": () => new Response(null, { status: 204 }),
  });
  await userEvent.click(await screen.findByRole("button", { name: /Notices/ }));
  await userEvent.click(screen.getByRole("button", { name: "Mark as read" }));
  expect(await screen.findByRole("button", { name: "Notices" })).toBeInTheDocument();
  expect(calls.some((call) => call.route === "POST /api/notices/n1/read")).toBe(true);
});

test("marking as read says why when it fails", async () => {
  open(<Bell />, {
    "GET /api/notices": () => json([unread]),
    "POST /api/notices/n1/read": () => json({ detail: "Try again later." }, 500),
  });
  await userEvent.click(await screen.findByRole("button", { name: /Notices/ }));
  await userEvent.click(screen.getByRole("button", { name: "Mark as read" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again later.");
});

test("Escape closes the panel", async () => {
  open(<Bell />, { "GET /api/notices": () => json([unread]) });
  await userEvent.click(await screen.findByRole("button", { name: /Notices/ }));
  // A browser closes a dialog on Escape with a cancel, then a close. jsdom does neither, so both are sent here.
  const panel = screen.getByRole("dialog", { name: "Notices" });
  fireEvent(panel, new Event("cancel", { cancelable: true }));
  fireEvent(panel, new Event("close"));
  expect(screen.queryByRole("dialog", { name: "Notices" })).toBeNull();
});

test("a press that is not Escape keeps the panel open", async () => {
  open(<Bell />, { "GET /api/notices": () => json([unread]) });
  await userEvent.click(await screen.findByRole("button", { name: /Notices/ }));
  fireEvent.keyDown(screen.getByRole("dialog", { name: "Notices" }), { key: "Enter" });
  expect(screen.getByRole("dialog", { name: "Notices" })).toBeInTheDocument();
});

test("the panel says when there are no notices", async () => {
  open(<Bell />, { "GET /api/notices": () => json([]) });
  await userEvent.click(await screen.findByRole("button", { name: "Notices" }));
  expect(await screen.findByText("No notices.")).toBeInTheDocument();
});

test("the panel says it is loading until the list arrives", async () => {
  open(<Bell />, { "GET /api/notices": () => new Promise<Response>(() => {}) });
  await userEvent.click(await screen.findByRole("button", { name: "Notices" }));
  expect(screen.getByRole("status")).toHaveTextContent("Loading");
  expect(screen.queryByText("No notices.")).toBeNull();
});

test("Close shuts an open panel without reading the list again", async () => {
  const calls = open(<Bell />, { "GET /api/notices": () => json([unread]) });
  const button = await screen.findByRole("button", { name: /Notices/ });
  await userEvent.click(button);
  const panel = screen.getByRole("dialog", { name: "Notices" });
  await userEvent.click(within(panel).getByRole("button", { name: "Close" }));
  // The browser fires close once a dialog has closed; jsdom does not, so it is sent here.
  fireEvent(panel, new Event("close"));
  expect(screen.queryByRole("dialog", { name: "Notices" })).toBeNull();
  expect(calls.filter((call) => call.route === "GET /api/notices")).toHaveLength(2);
});

test("a list that cannot be read says why", async () => {
  open(<Bell />, { "GET /api/notices": () => json({ detail: "Gone wrong." }, 500) });
  await userEvent.click(await screen.findByRole("button", { name: "Notices" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Gone wrong.");
});

test("the header shows the bell while automations are on, and not while they are off", async () => {
  open(<Header />, { "GET /api/config": () => json({ ...config, automations: true }), "GET /api/notices": () => json([]) });
  expect(await screen.findByRole("button", { name: "Notices" })).toBeInTheDocument();
});

test("the header has no bell while automations are off", async () => {
  const calls = open(<Header />, { "GET /api/config": () => json({ ...config, automations: false }) });
  expect(await screen.findByRole("link", { name: "Account" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: /Notices/ })).toBeNull();
  expect(calls.some((call) => call.route === "GET /api/notices")).toBe(false);
});

test("the bell waits for its list before it says anything about unread notices", async () => {
  open(<Bell />, { "GET /api/notices": () => new Promise<Response>(() => {}) });
  expect(await screen.findByRole("button", { name: "Notices" })).toBeInTheDocument();
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
});
