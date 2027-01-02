import { screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, test } from "vitest";
import StoreRoute from "@/app/store/page";
import InstalledRoute from "@/app/store/installed/page";
import AppRoute from "@/app/store/[id]/page";
import { router, url } from "./navigation";
import { Boundary, config, json, notFoundDigest, open, signedOut } from "./server";

const CATALOGUE = "GET /api/store/catalogue?limit=50";
const INSTALLED = "GET /api/store/installed";
const ONE = "GET /api/store/catalogue/twenty";
const ON = { "GET /api/config": () => json({ ...config, store: true }) };
const OFF = { "GET /api/config": () => json(config) };

afterEach(() => {
  url.id = "i1";
});

describe("the store's pages", () => {
  test("the catalogue is not there while the store is off, and says nothing of it", async () => {
    open(
      <Boundary>
        <StoreRoute />
      </Boundary>,
      OFF,
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("the catalogue is shown to the owner, with a link to the installed apps", async () => {
    const calls = open(<StoreRoute />, { ...ON, [CATALOGUE]: () => json({ apps: [], next: null }) });
    expect(await screen.findByRole("heading", { name: "App store" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Installed apps" })).toHaveAttribute("href", "/store/installed");
    expect(await screen.findByText("No app matches. Try another word or another group.")).toBeInTheDocument();
    expect(calls.some((call) => call.route === CATALOGUE)).toBe(true);
  });

  test("a visitor who is not signed in is sent to the login page", async () => {
    open(<StoreRoute />, { ...ON, "GET /api/auth/me": () => signedOut() });
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
  });

  test("the installed apps page is not there while the store is off", async () => {
    open(
      <Boundary>
        <InstalledRoute />
      </Boundary>,
      OFF,
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("the installed apps page lists the installs, with a link back to the store", async () => {
    open(<InstalledRoute />, { ...ON, [INSTALLED]: () => json({ apps: [] }) });
    expect(await screen.findByRole("heading", { name: "Installed apps" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Back to the store" })).toHaveAttribute("href", "/store");
    expect(await screen.findByText(/No app is installed yet/)).toBeInTheDocument();
  });

  test("one app's page is not there while the store is off", async () => {
    url.id = "twenty";
    open(
      <Boundary>
        <AppRoute />
      </Boundary>,
      OFF,
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("one app's page reads that app alone, by the slug in the address", async () => {
    url.id = "twenty";
    const calls = open(<AppRoute />, {
      ...ON,
      [ONE]: () => json({ slug: "twenty", name: "Twenty", group: "customers_support", licences: ["AGPL-3.0"], source: "https://github.com/twentyhq/twenty", what: "Open-source CRM.", installable: false, why: "Not yet." }),
    });
    expect(await screen.findByRole("heading", { name: "Twenty" })).toBeInTheDocument();
    expect(calls.some((call) => call.route === ONE)).toBe(true);
    expect(calls.some((call) => call.route === CATALOGUE)).toBe(false);
  });

  test("a visitor who is not signed in gets no app's page", async () => {
    url.id = "twenty";
    open(<AppRoute />, { ...ON, "GET /api/auth/me": () => signedOut() });
    await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
  });
});
