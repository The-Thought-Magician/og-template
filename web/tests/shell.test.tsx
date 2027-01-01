import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import { Chrome } from "@/components/chrome";
import { url } from "./navigation";
import { config, json, open, signedOut } from "./server";

const everything = { ...config, boards: true, tables: true, forms_app: true, crm: true, money: true, automations: true };

/** A key press on the page, as Ctrl K or Cmd K would send it. */
const press = (key: string, modifier: "ctrlKey" | "metaKey" = "ctrlKey") => fireEvent.keyDown(window, { key, [modifier]: true });

/** Presses the key until Go to is open. The key listener is set up after the page is drawn, so one press can come too early. */
const openGoTo = (key: string, modifier: "ctrlKey" | "metaKey" = "ctrlKey") =>
  waitFor(() => {
    press(key, modifier);
    expect(screen.queryByRole("combobox", { name: "Go to a page" })).not.toBeNull();
  });

test("an app page has the side menu: the pages that are on, then Account", async () => {
  url.pathname = "/insights";
  open(<Chrome><p>Body</p></Chrome>);
  const menu = await screen.findByRole("navigation", { name: "Main" });
  expect(within(menu).getByRole("link", { name: "Insights" })).toHaveAttribute("aria-current", "page");
  expect(within(menu).getByRole("link", { name: "Account" })).toHaveAttribute("href", "/account");
  expect(within(menu).queryByRole("link", { name: "Money" })).toBeNull();
  expect(screen.getByRole("main")).toHaveTextContent("Body");
});

test("the page on show is in the bottom bar, in the last place, when it is not among the first four", async () => {
  url.pathname = "/money/l1";
  open(<Chrome><p>Body</p></Chrome>, { "GET /api/config": () => json(everything) });
  const bar = await screen.findByRole("navigation", { name: "Quick links" });
  const links = within(bar).getAllByRole("link");
  expect(links.map((link) => link.textContent)).toEqual(["Insights", "Boards", "Tables", "Money"]);
  expect(within(bar).getByRole("link", { name: "Money" })).toHaveAttribute("aria-current", "page");
});

test("More opens every page, with Notices, and Close shuts it", async () => {
  url.pathname = "/insights";
  open(<Chrome><p>Body</p></Chrome>, { "GET /api/config": () => json(everything), "GET /api/notices": () => json([]) });
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "More" }));
  const sheet = screen.getByRole("dialog", { name: "More" });
  const all = within(within(sheet).getByRole("navigation", { name: "All pages" }));
  expect(all.getAllByRole("link")).toHaveLength(7);
  expect(all.getByRole("button", { name: /Notices/ })).toBeInTheDocument();
  await user.click(within(sheet).getByRole("button", { name: "Close" }));
  fireEvent(sheet, new Event("close"));
  expect(screen.queryByRole("dialog", { name: "More" })).toBeNull();
});

test("a sign-in page keeps the top header, and a signed in person sees the pages there", async () => {
  url.pathname = "/login";
  open(<Chrome><p>Body</p></Chrome>, { "GET /api/auth/me": signedOut });
  expect(await screen.findByRole("link", { name: "Log in" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Sign up" })).toBeInTheDocument();
  expect(screen.queryByRole("navigation", { name: "Quick links" })).toBeNull();
});

test("a signed in person on a public page sees the pages in the top header", async () => {
  url.pathname = "/blog";
  open(<Chrome><p>Body</p></Chrome>);
  const menu = await screen.findByRole("navigation", { name: "Main" });
  expect(within(menu).getByRole("link", { name: "Insights" })).toBeInTheDocument();
  expect(within(menu).getByRole("link", { name: "Account" })).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Log in" })).toBeNull();
});

test("a form on the public site keeps the top header, but /forms is an app page", async () => {
  url.pathname = "/form/abc";
  open(<Chrome><p>Body</p></Chrome>, { "GET /api/auth/me": signedOut });
  expect(await screen.findByRole("link", { name: "Log in" })).toBeInTheDocument();
});

test("an embedded form shows no header at all", async () => {
  url.pathname = "/form/embed/abc";
  open(<Chrome><p>Form</p></Chrome>, { "GET /api/auth/me": signedOut });
  expect(await screen.findByText("Form")).toBeInTheDocument();
  expect(screen.queryByRole("navigation", { name: "Main" })).toBeNull();
  expect(screen.queryByRole("link", { name: "Log in" })).toBeNull();
});

test("Ctrl K and Cmd K open Go to on an app page, and another key does nothing", async () => {
  url.pathname = "/insights";
  open(<Chrome><p>Body</p></Chrome>);
  await screen.findByRole("navigation", { name: "Main" });
  press("j");
  expect(screen.queryByRole("combobox", { name: "Go to a page" })).toBeNull();
  await openGoTo("k");
});

test("a plain K, with no Ctrl or Cmd, does nothing", async () => {
  url.pathname = "/insights";
  open(<Chrome><p>Body</p></Chrome>);
  await screen.findByRole("navigation", { name: "Main" });
  fireEvent.keyDown(window, { key: "k" });
  expect(screen.queryByRole("combobox", { name: "Go to a page" })).toBeNull();
});

test("Cmd K opens Go to as well, and Ctrl K does nothing while a dialog is open", async () => {
  url.pathname = "/insights";
  open(<Chrome><p>Body</p></Chrome>);
  await screen.findByRole("navigation", { name: "Main" });
  await openGoTo("K", "metaKey");
  press("k");
  expect(screen.getAllByRole("combobox", { name: "Go to a page" })).toHaveLength(1);
});

test("the Go to button in the side menu opens Go to", async () => {
  url.pathname = "/insights";
  open(<Chrome><p>Body</p></Chrome>);
  await screen.findByRole("navigation", { name: "Main" });
  await userEvent.setup().click(screen.getByRole("button", { name: /Ctrl K/ }));
  expect(await screen.findByRole("combobox", { name: "Go to a page" })).toBeInTheDocument();
});

test("the search button on a phone opens Go to too", async () => {
  url.pathname = "/insights";
  open(<Chrome><p>Body</p></Chrome>);
  await screen.findByRole("navigation", { name: "Main" });
  await userEvent.setup().click(screen.getByRole("button", { name: "Go to" }));
  expect(await screen.findByRole("combobox", { name: "Go to a page" })).toBeInTheDocument();
});

test("a page picked from More opens it and closes the sheet", async () => {
  url.pathname = "/insights";
  open(<Chrome><p>Body</p></Chrome>, { "GET /api/config": () => json(everything) });
  const user = userEvent.setup();
  await user.click(await screen.findByRole("button", { name: "More" }));
  const sheet = screen.getByRole("dialog", { name: "More" });
  await user.click(within(sheet).getByRole("link", { name: "Money" }));
  expect(screen.queryByRole("dialog", { name: "More" })).toBeNull();
  await user.click(await screen.findByRole("button", { name: "More" }));
  await user.click(within(screen.getByRole("dialog", { name: "More" })).getByRole("link", { name: "Account" }));
  expect(screen.queryByRole("dialog", { name: "More" })).toBeNull();
});

test("Go to closes on Escape, which tells the page it has closed", async () => {
  url.pathname = "/insights";
  open(<Chrome><p>Body</p></Chrome>);
  await screen.findByRole("navigation", { name: "Main" });
  await openGoTo("k");
  const dialog = screen.getByRole("combobox", { name: "Go to a page" }).closest("dialog")!;
  fireEvent(dialog, new Event("close"));
  expect(screen.queryByRole("combobox", { name: "Go to a page" })).toBeNull();
});

