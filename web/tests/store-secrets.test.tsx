import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test } from "vitest";
import { AppDetail } from "@/components/store/app-detail";
import { Installed } from "@/components/store/installed";
import { json, open } from "./server";

const row = (extra: Record<string, unknown> = {}) => ({
  id: "i1",
  slug: "listmonk",
  name: "Listmonk",
  status: "running",
  services: ["store-listmonk-app"],
  volumes: ["store-listmonk-data"],
  images: ["listmonk/listmonk:v5.0.0"],
  ports: { app: 20000, db: 20001 },
  addresses: [
    { label: "Open", url: "http://127.0.0.1:20000" },
    { label: "Database console", url: "http://127.0.0.1:20001" },
  ],
  last_error: null,
  created_at: "2027-01-01T00:00:00Z",
  updated_at: "2027-01-01T00:00:00Z",
  ...extra,
});
const LIST = "GET /api/store/installed";
const SECRETS = "POST /api/store/installed/i1/secrets";
const CATALOGUE = "GET /api/store/catalogue/listmonk";
const INSTALL = "POST /api/store/installed";

describe("the installed apps: addresses and passwords", () => {
  test("each address the owner opens is a link with its own words", async () => {
    open(<Installed />, { [LIST]: () => json({ apps: [row()] }) });
    const list = await screen.findByRole("list", { name: "Installed apps" });
    expect(within(list).getByRole("link", { name: "Open" })).toHaveAttribute("href", "http://127.0.0.1:20000");
    expect(within(list).getByRole("link", { name: "Database console" })).toHaveAttribute("href", "http://127.0.0.1:20001");
  });

  test("the passwords are shown on request, from the one call that gives them, and hidden again", async () => {
    const user = userEvent.setup();
    const calls = open(<Installed />, {
      [LIST]: () => json({ apps: [row()] }),
      [SECRETS]: () => json({ secrets: { APP_SECRET: "s3cret-value", DB_PASSWORD: "p4ss-value" } }),
    });
    await user.click(await screen.findByRole("button", { name: "Show passwords" }));
    expect(await screen.findByText("APP_SECRET")).toBeInTheDocument();
    expect(screen.getByText("s3cret-value")).toBeInTheDocument();
    expect(calls.filter((call) => call.route === SECRETS)).toHaveLength(1);
    await user.click(screen.getByRole("button", { name: "Hide passwords" }));
    expect(screen.queryByText("s3cret-value")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show passwords" })).toBeInTheDocument();
  });

  test("a removed app offers no passwords", async () => {
    open(<Installed />, { [LIST]: () => json({ apps: [row({ status: "removed" })] }) });
    await screen.findByRole("list", { name: "Installed apps" });
    expect(screen.queryByRole("button", { name: "Show passwords" })).not.toBeInTheDocument();
  });
});

describe("one app: the first-login note and the reason", () => {
  test("after an install, the first-login sentence is shown, and no secret is", async () => {
    const user = userEvent.setup();
    const app = {
      slug: "listmonk",
      name: "Listmonk",
      group: "customers_support",
      licences: ["AGPL-3.0"],
      source: "https://github.com/knadh/listmonk",
      what: "Newsletter and mailing list manager.",
      installable: true,
      why: null,
    };
    open(<AppDetail slug="listmonk" />, {
      [CATALOGUE]: () => json(app),
      [INSTALL]: () => json({ ...row(), first_login: "Open the address above and create the first account.", last_error: null }, 201),
    });
    await user.click(await screen.findByRole("button", { name: "Install" }));
    expect(await screen.findByText("Open the address above and create the first account.")).toBeInTheDocument();
    expect(screen.queryByText("s3cret-value")).not.toBeInTheDocument();
  });

  test("an app that cannot be installed shows its reason", async () => {
    const app = {
      slug: "odoo",
      name: "Odoo",
      group: "billing_accounts",
      licences: ["LGPL-3.0"],
      source: "https://github.com/odoo/odoo",
      what: "Business apps for sales, stock, accounts and more.",
      installable: false,
      why: "Its repository has no Docker or compose file, so no install can be read from it.",
    };
    open(<AppDetail slug="odoo" />, { "GET /api/store/catalogue/odoo": () => json(app) });
    expect(await screen.findByText(app.why)).toBeInTheDocument();
  });
});
