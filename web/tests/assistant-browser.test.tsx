import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { Browser } from "@/components/assistant/browser";
import { json, open } from "./server";

const GET = "GET /api/assistant/browser";
const ADD = "POST /api/assistant/browser/sites";
const REMOVE = "DELETE /api/assistant/browser/sites/shop.example.com";
const shop = { host: "shop.example.com", created_at: "2027-01-01T00:00:00Z" };
const running = { on: true, running: true, sites: [shop] };
const browser = (body: object) => () => json(body);
const deletes = (calls: ReturnType<typeof open>) => calls.filter((call) => call.route.startsWith("DELETE"));
const box = () => screen.getByRole("textbox", { name: "Site address" });

test("says the browser is off, and names the setting that turns it on", async () => {
  open(<Browser />, { [GET]: browser({ on: false, running: false, sites: [] }) });
  expect(await screen.findByText(/The browser is off\. Its setting, ASSISTANT_BROWSER_URL, is not set/)).toBeInTheDocument();
  expect(screen.queryByText(/google-chrome/)).not.toBeInTheDocument();
  expect(screen.getByText("No sites yet.")).toBeInTheDocument();
});

test("says the browser is not running, and gives the command that starts it", async () => {
  open(<Browser />, { [GET]: browser({ on: true, running: false, sites: [] }) });
  expect(await screen.findByText(/The browser is not running/)).toBeInTheDocument();
  expect(screen.getByText(/^google-chrome --user-data-dir=\$HOME\/\.og-assistant-chrome --remote-debugging-port=9224/)).toBeInTheDocument();
});

test("says the browser is running, and lists each site", async () => {
  open(<Browser />, { [GET]: browser(running) });
  expect(await screen.findByText("The browser is running.")).toBeInTheDocument();
  expect(within(await screen.findByRole("listitem")).getByText("shop.example.com")).toBeInTheDocument();
  expect(screen.queryByText("No sites yet.")).not.toBeInTheDocument();
});

test("removes a site only after a second press, and then focuses the heading", async () => {
  const calls = open(<Browser />, { [GET]: browser(running), [REMOVE]: () => new Response(null, { status: 204 }) });
  await userEvent.click(await screen.findByRole("button", { name: "Remove shop.example.com" }));
  expect(screen.getByText("Remove shop.example.com? The assistant can no longer open it.")).toBeInTheDocument();
  expect(deletes(calls)).toHaveLength(0);
  await userEvent.click(screen.getByRole("button", { name: "Yes, remove" }));
  expect(await screen.findByText("No sites yet.")).toBeInTheDocument();
  expect(deletes(calls)).toHaveLength(1);
  expect(screen.getByRole("heading", { name: "Browser" })).toHaveFocus();
});

test("keeps a site when the owner keeps it", async () => {
  const calls = open(<Browser />, { [GET]: browser(running) });
  await userEvent.click(await screen.findByRole("button", { name: "Remove shop.example.com" }));
  await userEvent.click(screen.getByRole("button", { name: "Keep it" }));
  expect(screen.getByRole("button", { name: "Remove shop.example.com" })).toBeInTheDocument();
  expect(deletes(calls)).toHaveLength(0);
});

test("says why a removal failed, and keeps the site", async () => {
  open(<Browser />, { [GET]: browser(running), [REMOVE]: () => json({ detail: "Try again in a minute." }, 500) });
  await userEvent.click(await screen.findByRole("button", { name: "Remove shop.example.com" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, remove" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again in a minute.");
  expect(screen.getByText("shop.example.com")).toBeInTheDocument();
});

test("says why the browser could not be read", async () => {
  open(<Browser />, { [GET]: () => json({ detail: "The database is down." }, 500) });
  expect(await screen.findByRole("alert")).toHaveTextContent("The database is down.");
  expect(screen.queryByText("Loading")).not.toBeInTheDocument();
});

test("adds a site from one box in a panel, sends the address as typed, and shows the new site", async () => {
  const calls = open(<Browser />, {
    [GET]: browser({ on: true, running: true, sites: [] }),
    [ADD]: () => json({ host: "bank.example.com", created_at: "2027-01-02T00:00:00Z" }, 201),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Add a site" }));
  await userEvent.type(box(), "https://Bank.example.com/login");
  await userEvent.click(screen.getByRole("button", { name: "Add" }));
  expect(await screen.findByText("bank.example.com")).toBeInTheDocument();
  expect(calls.find((call) => call.route === ADD)?.body).toEqual({ address: "https://Bank.example.com/login" });
  await waitFor(() => expect(screen.queryByRole("textbox", { name: "Site address" })).not.toBeInTheDocument());
});

test("says why a site was not added, and keeps the panel and the address", async () => {
  open(<Browser />, {
    [GET]: browser({ on: true, running: true, sites: [] }),
    [ADD]: () => json({ detail: "That is not a public name." }, 422),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Add a site" }));
  await userEvent.type(box(), "localhost");
  await userEvent.click(screen.getByRole("button", { name: "Add" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("That is not a public name.");
  expect(box()).toHaveValue("localhost");
});

test("closes the panel with its Close button and forgets the error", async () => {
  open(<Browser />, {
    [GET]: browser({ on: true, running: true, sites: [] }),
    [ADD]: () => json({ detail: "That site is already listed." }, 409),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Add a site" }));
  await userEvent.type(box(), "shop.example.com");
  await userEvent.click(screen.getByRole("button", { name: "Add" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("That site is already listed.");
  await userEvent.click(screen.getByRole("button", { name: "Close" }));
  await waitFor(() => expect(screen.queryByRole("textbox", { name: "Site address" })).not.toBeInTheDocument());
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
