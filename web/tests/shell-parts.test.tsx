import { render, screen, within } from "@testing-library/react";
import { expect, test } from "vitest";
import { Empty } from "@/components/empty";
import { Header } from "@/components/header";
import { Icon } from "@/components/icon";
import { Page } from "@/components/page";
import type { Config, User } from "@/lib/api";
import { isCurrent, navItems } from "@/lib/nav";
import { url } from "./navigation";
import { config, json, open, signedOut, user } from "./server";

test("an empty list says what is missing, with its icon and the button that makes the first", () => {
  render(<Empty icon="wallet" title="No entries yet"><button type="button">New entry</button></Empty>);
  expect(screen.getByText("No entries yet")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "New entry" })).toBeInTheDocument();
});

test("an icon is a drawing hidden from screen readers, in the colour of the text", () => {
  const { container, rerender } = render(<Icon name="plus" />);
  expect(container.querySelector("svg")).toHaveAttribute("aria-hidden", "true");
  rerender(<Icon name="x" className="size-6" />);
  expect(container.querySelector("svg")).toHaveAttribute("stroke", "currentColor");
});

test("a wide page has its title as a heading, its actions and its tabs in one row, and its body", async () => {
  open(
    <Page title="Money" wide actions={<button type="button">New entry</button>} tabs={<p>Sections</p>}>
      <p>Body</p>
    </Page>,
  );
  expect(await screen.findByRole("heading", { level: 1, name: "Money" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "New entry" })).toBeInTheDocument();
  expect(screen.getByText("Sections")).toBeInTheDocument();
  expect(screen.getByText("Body")).toBeInTheDocument();
  expect(document.title).toBe("Money · Acme");
});

test("a wide page without actions or tabs still shows its body", async () => {
  open(
    <Page title="Plain" wide>
      <p>Only body</p>
    </Page>,
  );
  expect(await screen.findByRole("heading", { level: 1, name: "Plain" })).toBeInTheDocument();
  expect(screen.getByText("Only body")).toBeInTheDocument();
});

test("a narrow page keeps its title and body as they were", async () => {
  open(
    <Page title="Narrow">
      <p>Narrow body</p>
    </Page>,
  );
  expect(await screen.findByRole("heading", { level: 1, name: "Narrow" })).toBeInTheDocument();
  expect(screen.getByText("Narrow body")).toBeInTheDocument();
});

/** The config with the features turned on or off, as the server sends it. */
const withFeatures = (features: Record<string, boolean>) => ({ ...config, ...features }) as unknown as Config;
const person: User = { ...user, plan: "free" };

test("the pages of a person are the ones that are on, then Teams and Account", () => {
  const all = withFeatures({ files: true, boards: true, tables: true, forms_app: true, crm: true, money: true, meetings: true, teams: true, automations: true });
  const { main, foot, notices } = navItems(all, { ...person, assistant: true });
  expect(main.map((item) => item.key)).toEqual(["insights", "files", "boards", "tables", "forms", "crm", "money", "meetings", "assistant"]);
  expect(foot.map((item) => item.key)).toEqual(["teams", "account"]);
  expect(notices).toBe(true);
  expect(navItems({ ...all, insights: false }, person).main.map((item) => item.key)).not.toContain("insights");
  const plain = navItems(withFeatures({}), person);
  expect(plain.main.map((item) => item.key)).toEqual(["insights"]);
  expect(plain.foot.map((item) => item.key)).toEqual(["account"]);
  expect(plain.notices).toBeFalsy();
});

test("the app store and the errors pages are listed for a person who may see them", () => {
  const menu = navItems(withFeatures({ insights: false, store: true }), { ...person, errors: true });
  expect(menu.main.map((item) => item.key)).toEqual(["store", "errors"]);
  expect(menu.main.map((item) => item.href)).toEqual(["/store", "/errors"]);
  expect(navItems(withFeatures({ insights: false }), person).main).toEqual([]);
});

test("a page is current on its own address and under it, but /forms is not /form", () => {
  expect(isCurrent("/money", "/money")).toBe(true);
  expect(isCurrent("/money/l1", "/money")).toBe(true);
  expect(isCurrent("/moneys", "/money")).toBe(false);
  expect(isCurrent("/forms", "/form")).toBe(false);
  expect(isCurrent("/form/x", "/form")).toBe(true);
});

test("the top header of a visitor says log in and sign up", async () => {
  url.pathname = "/";
  open(<Header />, { "GET /api/auth/me": signedOut });
  const menu = await screen.findByRole("navigation", { name: "Main" });
  expect(within(menu).getByRole("link", { name: "Log in" })).toBeInTheDocument();
  expect(within(menu).getByRole("link", { name: "Sign up" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: config.app_name })).toHaveAttribute("href", "/");
});

test("the top header of a signed in person lists their pages, with Notices when automations are on", async () => {
  url.pathname = "/blog";
  open(<Header />, { "GET /api/config": () => json({ ...config, automations: true }), "GET /api/notices": () => json([]) });
  const menu = await screen.findByRole("navigation", { name: "Main" });
  expect(await within(menu).findByRole("button", { name: /Notices/ })).toBeInTheDocument();
  expect(within(menu).getByRole("link", { name: "Account" })).toBeInTheDocument();
});

test("the page starts with a skip link that jumps over the menus to the page", async () => {
  const { default: RootLayout } = await import("@/app/layout");
  open(
    <RootLayout>
      <p>Page words</p>
    </RootLayout>,
  );
  const skip = await screen.findByRole("link", { name: "Skip to the page" });
  expect(skip).toHaveAttribute("href", "#main");
  expect(screen.getByText("Page words")).toBeInTheDocument();
});
