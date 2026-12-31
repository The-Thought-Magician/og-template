import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test, vi } from "vitest";
import { SessionProvider } from "@/components/session";
import { TableTabs } from "@/components/tables/table-tabs";
import type { Book, BookTable } from "@/lib/api";
import { config, json, serve, user } from "./server";

const tasks: BookTable = { id: "t1", title: "Tasks", rows: 0, columns: [], views: [] };
const projects: BookTable = { id: "t2", title: "Projects", rows: 0, columns: [], views: [] };
const book: Book = { id: "b1", title: "Plan", colour: "blue", archived: false, team_id: "t", role: "member", people: [], tables: [tasks, projects] };

/** The tabs of the page as they are for one table. The session stays mounted, as it does when a tab is opened. */
function tabsFor(table: BookTable) {
  const act = vi.fn(async (change: () => Promise<unknown>) => {
    await change();
    return true;
  });
  return (
    <SessionProvider>
      <TableTabs book={book} table={table} act={act} />
    </SessionProvider>
  );
}

describe("the tabs of a book", () => {
  test("a rename field shows the title of the table it is on, not the one typed for another", async () => {
    serve({ "GET /api/config": () => json(config), "GET /api/auth/me": () => json(user) });
    const { rerender } = render(tabsFor(tasks));
    const first = await screen.findByRole("form", { name: "Rename Tasks" });
    await userEvent.type(within(first).getByRole("textbox", { name: "Table name" }), "!");
    expect(within(first).getByRole("textbox", { name: "Table name" })).toHaveValue("Tasks!");
    rerender(tabsFor(projects));
    const second = screen.getByRole("form", { name: "Rename Projects" });
    expect(within(second).getByRole("textbox", { name: "Table name" })).toHaveValue("Projects");
  });
});
