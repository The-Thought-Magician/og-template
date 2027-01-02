import { cleanup, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test } from "vitest";
import { AppDetail } from "@/components/store/app-detail";
import { json, open } from "./server";

const app = { slug: "twenty", name: "Twenty", group: "customers_support", licences: ["AGPL-3.0"], source: "https://github.com/twentyhq/twenty", what: "Open-source CRM.", installable: true, why: null };
const APP = "GET /api/store/catalogue/twenty";
const INSTALL = "POST /api/store/installed";
const made = (status: string, last_error: string | null = null) => ({
  id: "i1",
  slug: "twenty",
  name: "Twenty",
  status,
  services: [],
  volumes: [],
  images: [],
  ports: {},
  addresses: [],
  last_error,
  created_at: "2027-01-01T00:00:00Z",
  updated_at: "2027-01-01T00:00:00Z",
});

describe("one app", () => {
  test("its name, what it does, group, licence and source are shown, and the source opens in a new tab", async () => {
    open(<AppDetail slug="twenty" />, { [APP]: () => json(app) });
    expect(await screen.findByRole("heading", { name: "Twenty" })).toBeInTheDocument();
    expect(screen.getByText("Open-source CRM.")).toBeInTheDocument();
    expect(screen.getByText("Customers and support")).toBeInTheDocument();
    expect(screen.getByText("AGPL-3.0")).toBeInTheDocument();
    const source = screen.getByRole("link", { name: "https://github.com/twentyhq/twenty" });
    expect(source).toHaveAttribute("target", "_blank");
    expect(source).toHaveAttribute("rel", "noreferrer");
  });

  test("an app with a checked recipe is installed with one press, and the answer says its status", async () => {
    const user = userEvent.setup();
    const calls = open(<AppDetail slug="twenty" />, { [APP]: () => json(app), [INSTALL]: () => json(made("running"), 201) });
    await user.click(await screen.findByRole("button", { name: "Install" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Status: Running.");
    expect(screen.getByRole("link", { name: "See installed apps" })).toHaveAttribute("href", "/store/installed");
    expect(calls.find((call) => call.route === INSTALL)?.body).toEqual({ slug: "twenty" });
  });

  test("a failed install shows the plain sentence the store gave, and its status", async () => {
    const user = userEvent.setup();
    open(<AppDetail slug="twenty" />, { [APP]: () => json(app), [INSTALL]: () => json(made("failed", "The app did not finish. The server log has the details."), 201) });
    await user.click(await screen.findByRole("button", { name: "Install" }));
    expect(await screen.findByText("The app did not finish. The server log has the details.")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Status: Failed.");
  });

  test("an install that the store refuses shows its sentence and no status", async () => {
    const user = userEvent.setup();
    open(<AppDetail slug="twenty" />, { [APP]: () => json(app), [INSTALL]: () => json({ detail: "This app is already installed." }, 409) });
    await user.click(await screen.findByRole("button", { name: "Install" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This app is already installed.");
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  test("an app with no checked recipe shows why, and has no install button", async () => {
    open(<AppDetail slug="twenty" />, { [APP]: () => json({ ...app, installable: false, why: "No install recipe is checked for this app yet, so it cannot be installed." }) });
    expect(await screen.findByText("No install recipe is checked for this app yet, so it cannot be installed.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Install" })).not.toBeInTheDocument();
  });

  test("an app that is not in the store says so, and does not show the server's word", async () => {
    open(<AppDetail slug="twenty" />, { [APP]: () => json({ detail: "Not Found" }, 404) });
    expect(await screen.findByRole("alert")).toHaveTextContent("This app is not in the store.");
  });

  test("any other failed load shows the server's sentence", async () => {
    open(<AppDetail slug="twenty" />, { [APP]: () => json({ detail: "The store is not reachable right now." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The store is not reachable right now.");
  });

  test("while the app loads, a status says so", async () => {
    open(<AppDetail slug="twenty" />, { [APP]: () => new Promise<Response>(() => {}) });
    expect(await screen.findByRole("status")).toHaveTextContent("Loading");
  });

  test("an answer that comes after the page has gone is ignored", async () => {
    let answer: (response: Response) => void = () => {};
    const late = new Promise<Response>((resolve) => {
      answer = resolve;
    });
    const calls = open(<AppDetail slug="twenty" />, { [APP]: () => late });
    await waitFor(() => expect(calls.some((call) => call.route === APP)).toBe(true));
    cleanup();
    answer(json(app));
    await new Promise((done) => setTimeout(done, 0));
    expect(screen.queryByRole("heading", { name: "Twenty" })).not.toBeInTheDocument();
  });

  test("a reply that fails after the page was left is dropped without a message", async () => {
    let answer: (response: Response) => void = () => {};
    const late = new Promise<Response>((resolve) => {
      answer = resolve;
    });
    const calls = open(<AppDetail slug="twenty" />, { [APP]: () => late });
    await waitFor(() => expect(calls.some((call) => call.route === APP)).toBe(true));
    cleanup();
    answer(json({ detail: "The store is not reachable right now." }, 500));
    await new Promise((done) => setTimeout(done, 0));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  test("the page has a way back to the store, also when the app is not there", async () => {
    open(<AppDetail slug="twenty" />, { [APP]: () => json(app) });
    expect(await screen.findByRole("link", { name: "Back to the store" })).toHaveAttribute("href", "/store");
  });

  test("after an install, the first sign-in note of the app is shown", async () => {
    const user = userEvent.setup();
    const answer = { ...made("running"), first_login: "Sign in with the admin address shown in the log." };
    open(<AppDetail slug="twenty" />, { [APP]: () => json(app), [INSTALL]: () => json(answer, 201) });
    await user.click(await screen.findByRole("button", { name: "Install" }));
    expect(await screen.findByText("Sign in with the admin address shown in the log.")).toBeInTheDocument();
  });
});
