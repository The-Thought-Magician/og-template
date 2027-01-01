import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test, vi } from "vitest";
import { SessionProvider } from "@/components/session";
import { TableChanges } from "@/components/tables/table-tabs";
import type { Book, BookTable } from "@/lib/api";
import { config, json, serve, user } from "./server";

const tasks: BookTable = { id: "t1", title: "Tasks", rows: 0, columns: [], views: [] };
const projects: BookTable = { id: "t2", title: "Projects", rows: 0, columns: [], views: [] };
const book: Book = { id: "b1", title: "Plan", colour: "blue", archived: false, team_id: "t", role: "member", people: [], tables: [tasks, projects] };

/** The changes of the page for one table, as the panel shows them. The session stays mounted, as it does when a tab is opened. */
function tabsFor(table: BookTable) {
  const act = vi.fn(async (change: () => Promise<unknown>) => {
    await change();
    return true;
  });
  return (
    <SessionProvider>
      <TableChanges book={book} table={table} act={act} />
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

  test("the panel holds the rename, the moves, and the form for a new table", async () => {
    serve({ "GET /api/config": () => json(config), "GET /api/auth/me": () => json(user) });
    render(tabsFor(tasks));
    expect(await screen.findByRole("form", { name: "Rename Tasks" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Move the table left" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Move the table right" })).toBeEnabled();
    expect(screen.getByRole("form", { name: "New table" })).toBeInTheDocument();
  });

  test("a table that cannot be added shows its sentence above the forms", async () => {
    serve({
      "GET /api/config": () => json(config),
      "GET /api/auth/me": () => json(user),
      "POST /api/books/b1/tables": () => json({ detail: "This book has 50 tables." }, 409),
    });
    render(tabsFor(tasks));
    await userEvent.type(within(await screen.findByRole("form", { name: "New table" })).getByRole("textbox", { name: "Table name" }), "Stock");
    await userEvent.click(screen.getByRole("button", { name: "Add the table" }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("This book has 50 tables.");
    expect(alert.closest("form")).toBeNull();
  });
});
