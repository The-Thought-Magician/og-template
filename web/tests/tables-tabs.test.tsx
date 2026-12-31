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
    await userEvent.click(await screen.findByText("Change the tables"));
    const first = await screen.findByRole("form", { name: "Rename Tasks" });
    await userEvent.type(within(first).getByRole("textbox", { name: "Table name" }), "!");
    expect(within(first).getByRole("textbox", { name: "Table name" })).toHaveValue("Tasks!");
    rerender(tabsFor(projects));
    const second = screen.getByRole("form", { name: "Rename Projects" });
    expect(within(second).getByRole("textbox", { name: "Table name" })).toHaveValue("Projects");
  });

  test("the changes sit in a closed panel under the tabs", async () => {
    serve({ "GET /api/config": () => json(config), "GET /api/auth/me": () => json(user) });
    render(tabsFor(tasks));
    const summary = await screen.findByText("Change the tables");
    const tabs = screen.getByRole("navigation", { name: "Tables" });
    expect(tabs.compareDocumentPosition(summary) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(summary.closest("details")).not.toHaveAttribute("open");
    expect(summary.closest("details")).toContainElement(screen.getByRole("form", { name: "New table" }));
  });

  test("a viewer sees the tabs and no panel", async () => {
    serve({ "GET /api/config": () => json(config), "GET /api/auth/me": () => json(user) });
    const viewing = { ...book, role: "viewer" as const };
    render(
      <SessionProvider>
        <TableTabs book={viewing} table={tasks} act={vi.fn()} />
      </SessionProvider>,
    );
    expect(await screen.findByRole("navigation", { name: "Tables" })).toBeInTheDocument();
    expect(screen.queryByText("Change the tables")).not.toBeInTheDocument();
  });

  test("a table that cannot be added shows its sentence outside the panel", async () => {
    serve({
      "GET /api/config": () => json(config),
      "GET /api/auth/me": () => json(user),
      "POST /api/books/b1/tables": () => json({ detail: "This book has 50 tables." }, 409),
    });
    render(tabsFor(tasks));
    await userEvent.click(await screen.findByText("Change the tables"));
    await userEvent.type(within(screen.getByRole("form", { name: "New table" })).getByRole("textbox", { name: "Table name" }), "Stock");
    await userEvent.click(screen.getByRole("button", { name: "Add the table" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("This book has 50 tables.");
    expect(alert.closest("details")).toBeNull();
  });
});
