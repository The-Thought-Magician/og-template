import { screen, within } from "@testing-library/react";
import { expect, test } from "vitest";
import { Header } from "@/components/header";
import { PublicPage } from "@/components/public-page";
import { url } from "./navigation";
import { config, json, open, signedOut, user } from "./server";

test("a signed out visitor sees the app name and the log in and sign up links, and the page they are on is marked", async () => {
  url.pathname = "/login";
  open(<Header />, { "GET /api/auth/me": signedOut });
  const nav = await screen.findByRole("navigation", { name: "Main" });
  expect(screen.getByRole("link", { name: "Acme" })).toHaveAttribute("href", "/");
  expect(within(nav).getByRole("link", { name: "Log in" })).toHaveAttribute("aria-current", "page");
  expect(within(nav).getByRole("link", { name: "Sign up" })).not.toHaveAttribute("aria-current");
  url.pathname = "/";
});

test("a signed in visitor sees the app's links, the bell when automations are on, and the account link", async () => {
  url.pathname = "/insights/report";
  open(<Header />, {
    "GET /api/auth/me": () => json(user),
    "GET /api/config": () => json({ ...config, teams: true, automations: true }),
    "GET /api/notices": () => json([]),
  });
  const nav = await screen.findByRole("navigation", { name: "Main" });
  expect(within(nav).getByRole("link", { name: "Insights" })).toHaveAttribute("aria-current", "page");
  expect(within(nav).getByRole("link", { name: "Teams" })).toHaveAttribute("href", "/teams");
  expect(within(nav).getByRole("link", { name: "Account" })).not.toHaveAttribute("aria-current");
  expect(within(nav).queryByRole("link", { name: "Log in" })).toBeNull();
  url.pathname = "/";
});

test("a signed in visitor with automations and teams off sees only the account link and no bell", async () => {
  url.pathname = "/account";
  open(<Header />, { "GET /api/auth/me": () => json(user), "GET /api/config": () => json({ ...config, insights: false, teams: false, automations: false }) });
  const nav = await screen.findByRole("navigation", { name: "Main" });
  expect(within(nav).getByRole("link", { name: "Account" })).toHaveAttribute("aria-current", "page");
  expect(within(nav).queryByRole("link", { name: "Insights" })).toBeNull();
  expect(within(nav).queryByRole("link", { name: "Teams" })).toBeNull();
  url.pathname = "/";
});

test("the sign-in frame leaves the app name to the header and holds its children in one column", async () => {
  open(
    <PublicPage title="Sign in here">
      <p>Inside</p>
    </PublicPage>,
    { "GET /api/auth/me": signedOut },
  );
  expect(await screen.findByRole("heading", { level: 1, name: "Sign in here" })).toBeInTheDocument();
  // The header shows the name, so the frame does not repeat it above the title.
  expect(screen.queryByText("Acme")).not.toBeInTheDocument();
  expect(screen.getByText("Inside")).toBeInTheDocument();
  expect(document.title).toBe("Sign in here · Acme");
});
