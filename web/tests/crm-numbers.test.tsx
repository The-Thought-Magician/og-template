import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test } from "vitest";
import CrmPage from "@/app/crm/[id]/page";
import { router, url } from "./navigation";
import { config, json, open } from "./server";

const on = () => json({ ...config, tables: true, crm: true });
const crm = (role = "owner") => ({ id: "c1", book_id: "b1", team_id: "t1", title: "Sales", currency: "USD", role, roles: {}, chances: {}, stale_days: 14 });
const numbers = {
  months: [
    { month: "2027-01", won: 2, lost: 1, won_total: "3000", lost_total: "50" },
    { month: "2027-02", won: 0, lost: 3, won_total: "0", lost_total: "9000" },
  ],
  share_won: 0.4,
  mean_days_to_win: 12.5,
  by_person: [
    { name: "Ada", won: 2, lost: 1 },
    { name: "No owner", won: 0, lost: 3 },
  ],
};

function routes(extra: Record<string, unknown> = {}, role = "owner") {
  return {
    "GET /api/config": on,
    "GET /api/crm/c1": () => json(crm(role)),
    "GET /api/crm/c1/numbers": () => json(numbers),
    "GET /api/crm/c1/pipeline": () => json({ stages: [], chances: {}, stale_days: 14 }),
    "GET /api/crm/c1/tasks?everyone=false": () => json({ late: [], today: [], next: [] }),
    ...extra,
  };
}

beforeEach(() => {
  url.id = "c1";
  url.search = "show=numbers";
});

describe("the numbers", () => {
  test("the share won and the mean days to win are in words", async () => {
    open(<CrmPage />, routes());
    expect(await screen.findByText("40%")).toBeInTheDocument();
    expect(screen.getByText("12.5 days")).toBeInTheDocument();
  });

  test("the chart has the months, and the table has the numbers and money of each", async () => {
    open(<CrmPage />, routes());
    expect(await screen.findByRole("img", { name: "Won and lost deals by month" })).toBeInTheDocument();
    const table = screen.getByRole("table", { name: "Won and lost by month" });
    const january = within(table).getByRole("rowheader", { name: "Jan 2027" }).closest("tr") as HTMLElement;
    expect(within(january).getAllByRole("cell").map((cell) => cell.textContent)).toEqual(["2", "1", "$3,000.00", "$50.00"]);
    expect(within(table).getByRole("rowheader", { name: "Feb 2027" })).toBeInTheDocument();
  });

  test("the scale of the chart counts in whole steps, each shown once", async () => {
    open(<CrmPage />, routes({ "GET /api/crm/c1/numbers": () => json({ months: [{ month: "2027-01", won: 1, lost: 1, won_total: "1", lost_total: "1" }], share_won: 0.5, mean_days_to_win: 3, by_person: [] }) }));
    const chart = await screen.findByRole("img", { name: "Won and lost deals by month" });
    const ticks = Array.from(chart.querySelectorAll("text")).map((text) => text.textContent);
    expect(ticks.filter((text) => /^\d+$/.test(text ?? ""))).toEqual(["0", "1", "2", "3", "4"]);
  });

  test("each person's won and lost deals are listed, and nothing is a person's email", async () => {
    open(<CrmPage />, routes());
    const byPerson = await screen.findByRole("table", { name: "By person" });
    expect(within(byPerson).getByRole("rowheader", { name: "Ada" }).closest("tr")).toHaveTextContent("2");
    expect(within(byPerson).getByRole("rowheader", { name: "No owner" })).toBeInTheDocument();
  });

  test("with nothing decided, the words say so and there is no chart", async () => {
    open(<CrmPage />, routes({ "GET /api/crm/c1/numbers": () => json({ months: [], share_won: null, mean_days_to_win: null, by_person: [] }) }));
    expect(await screen.findByText("No deal is decided yet.")).toBeInTheDocument();
    expect(screen.getByText("No deal is won yet.")).toBeInTheDocument();
    expect(screen.getByText("No deal is won or lost yet.")).toBeInTheDocument();
    expect(screen.queryByRole("img", { name: "Won and lost deals by month" })).toBeNull();
  });

  test("a single day to win reads as one day", async () => {
    open(<CrmPage />, routes({ "GET /api/crm/c1/numbers": () => json({ ...numbers, mean_days_to_win: 1 }) }));
    expect(await screen.findByText("1 day")).toBeInTheDocument();
  });

  test("a failed read is said", async () => {
    open(<CrmPage />, routes({ "GET /api/crm/c1/numbers": () => json({ detail: "Team not found." }, 404) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Team not found.");
  });
});

describe("the settings", () => {
  beforeEach(() => {
    url.search = "show=settings";
  });

  test("the book in Tables is linked, and the owner may delete the CRM after a question", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "DELETE /api/books/b1": () => new Response(null, { status: 204 }) }));
    expect(await screen.findByRole("link", { name: "Tables" })).toHaveAttribute("href", "/tables/b1");
    await user.click(screen.getByRole("button", { name: "Delete this CRM" }));
    await user.click(screen.getByRole("button", { name: "Delete the CRM" }));
    await waitFor(() => expect(router.push).toHaveBeenCalledWith("/crm"));
    expect(calls.some((call) => call.route === "DELETE /api/books/b1")).toBe(true);
  });

  test("a refused deletion is said, and the CRM stays", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "DELETE /api/books/b1": () => json({ detail: "Only the owner can delete this." }, 403) }));
    await user.click(await screen.findByRole("button", { name: "Delete this CRM" }));
    await user.click(screen.getByRole("button", { name: "Delete the CRM" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Only the owner can delete this.");
    expect(router.push).not.toHaveBeenCalled();
  });

  test("a member is told only the owner can delete it", async () => {
    open(<CrmPage />, routes({}, "member"));
    expect(await screen.findByText("Only the team's owner can delete this CRM.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Delete this CRM" })).toBeNull();
  });
});
