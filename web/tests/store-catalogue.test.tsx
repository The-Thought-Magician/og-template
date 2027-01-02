import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test } from "vitest";
import { Catalogue } from "@/components/store/catalogue";
import { json, open } from "./server";

const twenty = { slug: "twenty", name: "Twenty", group: "customers_support", licences: ["AGPL-3.0"], source: "https://github.com/twentyhq/twenty", what: "Open-source CRM.", installable: false, why: "No install recipe is checked for this app yet, so it cannot be installed." };
const libredesk = { ...twenty, slug: "libredesk", name: "Libredesk", what: "Support desk.", group: "chat_meetings" };
const CATALOGUE = "GET /api/store/catalogue?limit=50";

/** A response that waits until the test lets it go, so that a filter can change first. */
function deferred() {
  let answer: (response: Response) => void = () => {};
  const response = new Promise<Response>((resolve) => {
    answer = resolve;
  });
  return { response: () => response, answer };
}

describe("the catalogue", () => {
  test("each app shows its group and licence, and its name opens the app's page", async () => {
    open(<Catalogue />, { [CATALOGUE]: () => json({ apps: [twenty], next: null }) });
    const list = await screen.findByRole("list", { name: "Apps" });
    expect(within(list).getByRole("link", { name: "Twenty" })).toHaveAttribute("href", "/store/twenty");
    expect(within(list).getByText("Open-source CRM.")).toBeInTheDocument();
    expect(within(list).getByText("Customers and support · AGPL-3.0")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show more" })).not.toBeInTheDocument();
  });

  test("while the first page loads, a status says so", async () => {
    const waiting = deferred();
    open(<Catalogue />, { [CATALOGUE]: waiting.response });
    await screen.findByRole("search", { name: "Find an app" });
    expect(screen.getByRole("status")).toHaveTextContent("Loading");
    waiting.answer(json({ apps: [], next: null }));
    expect(await screen.findByText("No app matches. Try another word or another group.")).toBeInTheDocument();
  });

  test("a failed first page shows the server's sentence and no list", async () => {
    open(<Catalogue />, { [CATALOGUE]: () => json({ detail: "The store is not reachable right now." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The store is not reachable right now.");
    expect(screen.queryByRole("list", { name: "Apps" })).not.toBeInTheDocument();
  });

  test("a group and a search are sent together, with the search trimmed", async () => {
    const user = userEvent.setup();
    const calls = open(<Catalogue />, {
      [CATALOGUE]: () => json({ apps: [twenty, libredesk], next: null }),
      [`${CATALOGUE}&group=chat_meetings`]: () => json({ apps: [libredesk], next: null }),
      [`${CATALOGUE}&group=chat_meetings&q=desk`]: () => json({ apps: [libredesk], next: null }),
    });
    await screen.findByRole("list", { name: "Apps" });
    await user.selectOptions(screen.getByRole("combobox", { name: "Group" }), "chat_meetings");
    expect(await screen.findByRole("link", { name: "Libredesk" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Twenty" })).not.toBeInTheDocument();
    const form = screen.getByRole("search", { name: "Find an app" });
    await user.type(within(form).getByRole("searchbox", { name: "Search the apps" }), "  desk ");
    await user.click(within(form).getByRole("button", { name: "Search" }));
    expect(await screen.findByRole("link", { name: "Libredesk" })).toBeInTheDocument();
    const listed = calls.map((call) => call.route).filter((route) => route.startsWith("GET /api/store"));
    expect(listed).toEqual([CATALOGUE, `${CATALOGUE}&group=chat_meetings`, `${CATALOGUE}&group=chat_meetings&q=desk`]);
  });

  test("a search with no match says so", async () => {
    const user = userEvent.setup();
    open(<Catalogue />, {
      [CATALOGUE]: () => json({ apps: [twenty], next: null }),
      [`${CATALOGUE}&q=zzz`]: () => json({ apps: [], next: null }),
    });
    await screen.findByRole("list", { name: "Apps" });
    const form = screen.getByRole("search", { name: "Find an app" });
    await user.type(within(form).getByRole("searchbox", { name: "Search the apps" }), "zzz");
    await user.click(within(form).getByRole("button", { name: "Search" }));
    expect(await screen.findByText("No app matches. Try another word or another group.")).toBeInTheDocument();
  });

  test("a failed filter shows the server's sentence", async () => {
    const user = userEvent.setup();
    open(<Catalogue />, {
      [CATALOGUE]: () => json({ apps: [twenty], next: null }),
      [`${CATALOGUE}&group=billing_accounts`]: () => json({ detail: "Try the group again." }, 500),
    });
    await screen.findByRole("list", { name: "Apps" });
    await user.selectOptions(screen.getByRole("combobox", { name: "Group" }), "billing_accounts");
    expect(await screen.findByRole("alert")).toHaveTextContent("Try the group again.");
  });

  test("a first page that comes back after the filter changed is dropped", async () => {
    const user = userEvent.setup();
    const slow = deferred();
    open(<Catalogue />, {
      [CATALOGUE]: slow.response,
      [`${CATALOGUE}&group=chat_meetings`]: () => json({ apps: [libredesk], next: null }),
    });
    await user.selectOptions(await screen.findByRole("combobox", { name: "Group" }), "chat_meetings");
    expect(await screen.findByRole("link", { name: "Libredesk" })).toBeInTheDocument();
    slow.answer(json({ apps: [twenty], next: null }));
    await new Promise((done) => setTimeout(done, 0));
    expect(screen.queryByRole("link", { name: "Twenty" })).not.toBeInTheDocument();
  });

  test("a first page that fails after the filter changed shows nothing", async () => {
    const user = userEvent.setup();
    const slow = deferred();
    open(<Catalogue />, {
      [CATALOGUE]: slow.response,
      [`${CATALOGUE}&group=chat_meetings`]: () => json({ apps: [libredesk], next: null }),
    });
    await user.selectOptions(await screen.findByRole("combobox", { name: "Group" }), "chat_meetings");
    expect(await screen.findByRole("link", { name: "Libredesk" })).toBeInTheDocument();
    slow.answer(json({ detail: "Too late." }, 500));
    await new Promise((done) => setTimeout(done, 0));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });

  test("show more adds the next page after the first, and the button goes at the end", async () => {
    const user = userEvent.setup();
    const calls = open(<Catalogue />, {
      [CATALOGUE]: () => json({ apps: [twenty], next: "twenty" }),
      [`${CATALOGUE}&after=twenty`]: () => json({ apps: [libredesk], next: null }),
    });
    await screen.findByRole("list", { name: "Apps" });
    await user.click(screen.getByRole("button", { name: "Show more" }));
    expect(await screen.findByRole("link", { name: "Libredesk" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Twenty" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show more" })).not.toBeInTheDocument();
    expect(calls.at(-1)?.route).toBe(`${CATALOGUE}&after=twenty`);
  });

  test("a failed show more keeps the apps already shown and says why", async () => {
    const user = userEvent.setup();
    open(<Catalogue />, {
      [CATALOGUE]: () => json({ apps: [twenty], next: "twenty" }),
      [`${CATALOGUE}&after=twenty`]: () => json({ detail: "Try again in a moment." }, 500),
    });
    await screen.findByRole("list", { name: "Apps" });
    await user.click(screen.getByRole("button", { name: "Show more" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Try again in a moment.");
    expect(screen.getByRole("link", { name: "Twenty" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Show more" })).toBeEnabled();
  });
});
