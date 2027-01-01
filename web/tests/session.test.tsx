import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderToStaticMarkup } from "react-dom/server";
import { expect, test } from "vitest";
import RootLayout from "@/app/layout";
import Home from "@/app/page";
import { Header } from "@/components/header";
import { router, url } from "./navigation";
import { config, json, open, signedOut, user } from "./server";

test("the layout sets the language and shows loading first", () => {
  const html = renderToStaticMarkup(<RootLayout><p>Body</p></RootLayout>);
  expect(html).toContain('<html lang="en" class="font-app">');
  expect(html).toContain("Loading");
  expect(html).not.toContain("Body");
});

test("shows why loading failed and tries again", async () => {
  open(<Home />, {
    "GET /api/auth/me": signedOut,
    "GET /api/config": [() => json({ detail: "The database is down." }, 503), () => json(config)],
  });
  expect(await screen.findByRole("alert")).toHaveTextContent("The database is down.");
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(await screen.findByRole("heading", { level: 1, name: "Reports you can check, on live data" })).toBeInTheDocument();
});

test("does not treat a failed session check as signed out", async () => {
  open(<Home />, { "GET /api/auth/me": () => json({ detail: "The database is down." }, 500) });
  expect(await screen.findByRole("alert")).toHaveTextContent("The database is down.");
});

test("tells a signed out visitor what the app does", async () => {
  open(<Home />, { "GET /api/auth/me": signedOut });
  expect((await screen.findAllByRole("link", { name: "Create an account" }))[0]).toHaveAttribute("href", "/signup");
  expect(screen.getByRole("link", { name: "I already have an account" })).toHaveAttribute("href", "/login");
  expect(document.title).toBe("Acme");
  expect(router.replace).not.toHaveBeenCalled();
});

test("the current page is marked in the header", async () => {
  url.pathname = "/account";
  open(<Header />, { "GET /api/auth/me": () => json(user), "GET /api/config": () => json({ ...config, insights: true }) });
  await screen.findByRole("link", { name: "Acme" });
  expect(screen.getByRole("link", { name: "Account" })).toHaveAttribute("aria-current", "page");
  expect(screen.getByRole("link", { name: "Insights" })).not.toHaveAttribute("aria-current");
});

test("the header links to every feature that is on for a signed in visitor with the assistant", async () => {
  const all = { ...config, insights: true, files: true, boards: true, tables: true, forms_app: true, crm: true, money: true, meetings: true, teams: true };
  open(<Header />, { "GET /api/config": () => json(all), "GET /api/auth/me": () => json({ ...user, assistant: true }) });
  await screen.findByRole("link", { name: "Account" });
  const names = screen.getAllByRole("link").map((link) => link.textContent);
  expect(names).toEqual(["Acme", "Insights", "Files", "Boards", "Tables", "Forms", "CRM", "Money", "Meetings", "Teams", "Assistant", "Account"]);
});

test.each([
  [true, "/insights"],
  [false, "/account"],
])("with insights %s, sends a signed in visitor to %s", async (insights, path) => {
  open(<Home />, { "GET /api/config": () => json({ ...config, insights }) });
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith(path));
});

test.each([
  ["signed in", () => json(user), true, ["Acme", "Insights", "Account"]],
  ["signed in without insights", () => json(user), false, ["Acme", "Account"]],
  ["signed out", signedOut, true, ["Acme", "Log in", "Sign up"]],
])("links in the header when %s", async (_name, me, insights, names) => {
  open(<Header />, { "GET /api/auth/me": me, "GET /api/config": () => json({ ...config, insights }) });
  await screen.findByRole("link", { name: "Acme" });
  expect(screen.getAllByRole("link").map((link) => link.textContent)).toEqual(names);
});

test.each([
  [true, "Pick a source and get a short report in plain words. Findings show the numbers they came from, and you can ask questions about it."],
  [false, "Create an account and manage your plan."],
])("with insights %s, the home sentence matches what the app does", async (insights, sentence) => {
  open(<Home />, { "GET /api/auth/me": signedOut, "GET /api/config": () => json({ ...config, insights }) });
  expect(await screen.findByText(sentence)).toBeInTheDocument();
});
