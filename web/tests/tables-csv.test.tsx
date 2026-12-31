import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import { CsvImport } from "@/components/tables/csv-import";
import { ExportCsv, fileNameOf } from "@/components/tables/csv-export";
import type { Book, BookSummary, BookTable, TableView, TeamSummary } from "@/lib/api";
import { EMPTY_DRAFT } from "@/lib/table-filter";
import { json, open } from "./server";

const table: BookTable = { id: "t1", title: "Tasks / Q1", rows: 1, columns: [{ id: "c1", title: "Name", kind: "text", options: {} }], views: [] };
const view: TableView = { id: "v1", title: "Grid", kind: "grid", options: { hidden: ["c2"] }, shared: null };
const team: TeamSummary = { id: "t1", name: "Acme team", role: "member", pro: false };
const books: BookSummary[] = [
  { id: "b1", title: "Plan", colour: "blue", archived: false },
  { id: "b2", title: "Old", colour: "red", archived: true },
];
const look = {
  columns: [
    { title: "Name", kind: "text", samples: ["Ann", "Ben"] },
    { title: "Due", kind: "date", samples: ["2026-01-02"] },
  ],
  rows: 2,
};
const file = () => new File(["Name,Due\nAnn,2026-01-02\n"], "people.csv", { type: "text/csv" });
const planned: Book = {
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  team_id: "t1",
  role: "member",
  people: [],
  tables: [
    {
      id: "t9",
      title: "Tasks",
      rows: 0,
      views: [],
      columns: [
        { id: "c1", title: "name", kind: "text", options: {} },
        { id: "c2", title: "Due", kind: "date", options: {} },
        { id: "c3", title: "Owner", kind: "person", options: {} },
      ],
    },
  ],
};
const importPath = (into: object) => `POST /api/teams/t1/import/csv?into=${encodeURIComponent(JSON.stringify(into))}`;

beforeEach(() => {
  vi.clearAllMocks();
  URL.createObjectURL = vi.fn(() => "blob:csv");
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("exporting a table", () => {
  test("names the file after the table, with the characters a file name should not hold written as _", () => {
    expect(fileNameOf("Tasks / Q1")).toBe("Tasks _ Q1.csv");
    expect(fileNameOf("Plan 2.0-final_x")).toBe("Plan 2.0-final_x.csv");
  });

  test("sends the view, the filter, the sort, the search and the hidden columns, then downloads the file", async () => {
    const calls = open(<ExportCsv table={table} view={view} draft={EMPTY_DRAFT} search="ann" />, {
      "POST /api/tables/t1/export": () => new Response("Name\r\nAnn\r\n", { headers: { "content-type": "text/csv" } }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Export as CSV" }));
    await waitFor(() => expect(HTMLAnchorElement.prototype.click).toHaveBeenCalled());
    const sent = calls.find((call) => call.route === "POST /api/tables/t1/export");
    expect(sent?.body).toMatchObject({ view: "v1", filter: { all: [] }, search: "ann", sort: [], hidden: ["c2"] });
    expect(URL.createObjectURL).toHaveBeenCalled();
    expect(URL.revokeObjectURL).toHaveBeenCalledWith("blob:csv");
  });

  test("sends no search when the search is empty", async () => {
    const calls = open(<ExportCsv table={table} view={{ ...view, options: {} }} draft={EMPTY_DRAFT} search="" />, {
      "POST /api/tables/t1/export": () => new Response("Name\r\n", { headers: { "content-type": "text/csv" } }),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Export as CSV" }));
    await waitFor(() => expect(URL.createObjectURL).toHaveBeenCalled());
    expect(calls.find((call) => call.route === "POST /api/tables/t1/export")?.body).toMatchObject({ search: null, hidden: [] });
  });

  test("says why the export failed", async () => {
    open(<ExportCsv table={table} view={view} draft={EMPTY_DRAFT} search="" />, {
      "POST /api/tables/t1/export": () => json({ detail: "The rows took too long to read." }, 422),
    });
    await userEvent.click(await screen.findByRole("button", { name: "Export as CSV" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The rows took too long to read.");
    expect(URL.createObjectURL).not.toHaveBeenCalled();
  });
});

describe("importing a CSV file", () => {
  test("reads the file and shows its columns with their kinds and samples", async () => {
    open(<CsvImport team={team} books={books} onMade={vi.fn()} />, { "POST /api/teams/t1/import/csv/look": () => json(look) });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    expect(await screen.findByText("2 rows, 2 columns.")).toBeInTheDocument();
    const list = screen.getByRole("list");
    expect(list).toHaveTextContent("Name");
    expect(list).toHaveTextContent("Ann, Ben");
    expect(list).toHaveTextContent("2026-01-02");
  });

  test("shows a column with no values as having none", async () => {
    open(<CsvImport team={team} books={books} onMade={vi.fn()} />, {
      "POST /api/teams/t1/import/csv/look": () => json({ columns: [{ title: "Notes", kind: "text", samples: [] }], rows: 0 }),
    });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    expect(await screen.findByText(/no values/)).toBeInTheDocument();
    expect(screen.getByText("0 rows, 1 column.")).toBeInTheDocument();
  });

  test("says why a file was refused", async () => {
    open(<CsvImport team={team} books={books} onMade={vi.fn()} />, {
      "POST /api/teams/t1/import/csv/look": () => json({ detail: "The file is larger than 20 MB." }, 413),
    });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    expect(await screen.findByRole("alert")).toHaveTextContent("The file is larger than 20 MB.");
    expect(screen.queryByRole("button", { name: "Import the file" })).not.toBeInTheDocument();
  });

  test("makes a new book and says how many rows and cells were left out", async () => {
    const onMade = vi.fn();
    const into = { into: "book", title: "people", colour: "blue" };
    open(<CsvImport team={team} books={books} onMade={onMade} />, {
      "POST /api/teams/t1/import/csv/look": () => json(look),
      [importPath(into)]: () => json({ book_id: "b3", table_id: "t3", rows: 2, left_out: { Due: 1 } }, 201),
    });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    await userEvent.click(await screen.findByRole("button", { name: "Import the file" }));
    expect(await screen.findByText("Made 2 rows.")).toBeInTheDocument();
    expect(screen.getByText("Due: 1")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Open the book" })).toHaveAttribute("href", "/tables/b3");
    expect(onMade).toHaveBeenCalled();
  });

  test("makes a new table of a book, with the name of the file and a book chosen", async () => {
    const into = { into: "table", book: "b1", title: "people" };
    open(<CsvImport team={team} books={books} onMade={vi.fn()} />, {
      "POST /api/teams/t1/import/csv/look": () => json(look),
      "GET /api/books/b1": () => json(planned),
      [importPath(into)]: () => json({ book_id: "b1", table_id: "t4", rows: 2, left_out: {} }, 201),
    });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    await userEvent.click(await screen.findByRole("radio", { name: "In a new table of a book" }));
    const submit = screen.getByRole("button", { name: "Import the file" });
    expect(submit).toBeDisabled();
    await userEvent.selectOptions(screen.getByLabelText("Book"), "b1");
    expect(screen.getByRole("button", { name: "Import the file" })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: "Import the file" }));
    expect(await screen.findByText("Made 2 rows.")).toBeInTheDocument();
    expect(screen.getByText("No cell was left out.")).toBeInTheDocument();
  });

  test("lists only the books that are not archived", async () => {
    open(<CsvImport team={team} books={books} onMade={vi.fn()} />, { "POST /api/teams/t1/import/csv/look": () => json(look) });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    await userEvent.click(await screen.findByRole("radio", { name: "In a new table of a book" }));
    const select = screen.getByLabelText("Book");
    expect(within(select).getByRole("option", { name: "Plan" })).toBeInTheDocument();
    expect(within(select).queryByRole("option", { name: "Old" })).not.toBeInTheDocument();
  });

  test("pairs each file column with the column of the same title, ignoring case, and offers no link, person or worked-out column", async () => {
    const into = { into: "existing", table: "t9", columns: [{ from: "Name", to: "c1" }, { from: "Due", to: "c2" }] };
    open(<CsvImport team={team} books={books} onMade={vi.fn()} />, {
      "POST /api/teams/t1/import/csv/look": () => json(look),
      "GET /api/books/b1": () => json(planned),
      [importPath(into)]: () => json({ book_id: "b1", table_id: "t9", rows: 2, left_out: { Due: 1 } }, 201),
    });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    await userEvent.click(await screen.findByRole("radio", { name: "In an existing table" }));
    await userEvent.selectOptions(screen.getByLabelText("Book"), "b1");
    await userEvent.selectOptions(await screen.findByLabelText("Table"), "t9");
    expect(screen.getByLabelText("Put Name in")).toHaveValue("c1");
    expect(screen.getByLabelText("Put Due in")).toHaveValue("c2");
    expect(within(screen.getByLabelText("Put Name in")).queryByRole("option", { name: "Owner" })).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Import the file" }));
    expect(await screen.findByText("Cells left out, by column:")).toBeInTheDocument();
    expect(screen.getByText("Due: 1")).toBeInTheDocument();
  });

  test("leaves out a file column that is put nowhere", async () => {
    const into = { into: "existing", table: "t9", columns: [{ from: "Due", to: "c2" }] };
    open(<CsvImport team={team} books={books} onMade={vi.fn()} />, {
      "POST /api/teams/t1/import/csv/look": () => json(look),
      "GET /api/books/b1": () => json(planned),
      [importPath(into)]: () => json({ book_id: "b1", table_id: "t9", rows: 2, left_out: {} }, 201),
    });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    await userEvent.click(await screen.findByRole("radio", { name: "In an existing table" }));
    await userEvent.selectOptions(screen.getByLabelText("Book"), "b1");
    await userEvent.selectOptions(await screen.findByLabelText("Table"), "t9");
    await userEvent.selectOptions(screen.getByLabelText("Put Name in"), "");
    await userEvent.click(screen.getByRole("button", { name: "Import the file" }));
    expect(await screen.findByText("No cell was left out.")).toBeInTheDocument();
  });

  test("choosing no file clears what was read", async () => {
    open(<CsvImport team={team} books={books} onMade={vi.fn()} />, { "POST /api/teams/t1/import/csv/look": () => json(look) });
    const input = await screen.findByLabelText("CSV file");
    await userEvent.upload(input, file());
    expect(await screen.findByText("2 rows, 2 columns.")).toBeInTheDocument();
    fireEvent.change(input, { target: { files: [] } });
    await waitFor(() => expect(screen.queryByText("2 rows, 2 columns.")).not.toBeInTheDocument());
    expect(screen.queryByRole("button", { name: "Import the file" })).not.toBeInTheDocument();
  });

  test("counts one row and one column in the singular", async () => {
    open(<CsvImport team={team} books={books} onMade={vi.fn()} />, {
      "POST /api/teams/t1/import/csv/look": () => json({ columns: [{ title: "Name", kind: "text", samples: ["Ann"] }], rows: 1 }),
    });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    expect(await screen.findByText("1 row, 1 column.")).toBeInTheDocument();
  });

  test("says one row when one row was made", async () => {
    const into = { into: "book", title: "people", colour: "blue" };
    open(<CsvImport team={team} books={books} onMade={vi.fn()} />, {
      "POST /api/teams/t1/import/csv/look": () => json(look),
      [importPath(into)]: () => json({ book_id: "b3", table_id: "t3", rows: 1, left_out: {} }, 201),
    });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    await userEvent.click(await screen.findByRole("button", { name: "Import the file" }));
    expect(await screen.findByText("Made 1 row.")).toBeInTheDocument();
  });

  test("names the new book and picks its colour", async () => {
    const into = { into: "book", title: "Team plan", colour: "red" };
    const calls = open(<CsvImport team={team} books={books} onMade={vi.fn()} />, {
      "POST /api/teams/t1/import/csv/look": () => json(look),
      [importPath(into)]: () => json({ book_id: "b3", table_id: "t3", rows: 2, left_out: {} }, 201),
    });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    await userEvent.clear(screen.getByLabelText("Book name"));
    await userEvent.type(screen.getByLabelText("Book name"), "Team plan");
    await userEvent.selectOptions(screen.getByLabelText("Colour"), "red");
    await userEvent.click(screen.getByRole("button", { name: "Import the file" }));
    expect(await screen.findByText("Made 2 rows.")).toBeInTheDocument();
    expect(calls.some((call) => call.route === importPath(into))).toBe(true);
  });

  test("names the new table", async () => {
    const into = { into: "table", book: "b1", title: "Lists" };
    open(<CsvImport team={team} books={books} onMade={vi.fn()} />, {
      "POST /api/teams/t1/import/csv/look": () => json(look),
      "GET /api/books/b1": () => json(planned),
      [importPath(into)]: () => json({ book_id: "b1", table_id: "t4", rows: 2, left_out: {} }, 201),
    });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    await userEvent.click(await screen.findByRole("radio", { name: "In a new table of a book" }));
    await userEvent.selectOptions(screen.getByLabelText("Book"), "b1");
    await userEvent.clear(screen.getByLabelText("Table name"));
    await userEvent.type(screen.getByLabelText("Table name"), "Lists");
    await userEvent.click(screen.getByRole("button", { name: "Import the file" }));
    expect(await screen.findByText("Made 2 rows.")).toBeInTheDocument();
  });

  test("a submit that is not ready sends nothing", async () => {
    const calls = open(<CsvImport team={team} books={books} onMade={vi.fn()} />, { "POST /api/teams/t1/import/csv/look": () => json(look) });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    await userEvent.clear(screen.getByLabelText("Book name"));
    fireEvent.submit(screen.getByRole("form", { name: "Import a CSV file" }));
    expect(calls.some((call) => call.route.startsWith("POST /api/teams/t1/import/csv?"))).toBe(false);
    expect(screen.getByRole("button", { name: "Import the file" })).toBeDisabled();
  });

  test("says why a book could not be read, and choosing no book clears its table", async () => {
    const calls = open(<CsvImport team={team} books={books} onMade={vi.fn()} />, {
      "POST /api/teams/t1/import/csv/look": () => json(look),
      "GET /api/books/b1": () => json(planned),
    });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    await userEvent.click(await screen.findByRole("radio", { name: "In an existing table" }));
    await userEvent.selectOptions(screen.getByLabelText("Book"), "b1");
    expect(await screen.findByLabelText("Table")).toBeInTheDocument();
    await userEvent.selectOptions(screen.getByLabelText("Book"), "");
    expect(screen.queryByLabelText("Table")).not.toBeInTheDocument();
    expect(calls.filter((call) => call.route === "GET /api/books/b1")).toHaveLength(1);
  });

  test("a book that cannot be read says why", async () => {
    open(<CsvImport team={team} books={books} onMade={vi.fn()} />, {
      "POST /api/teams/t1/import/csv/look": () => json(look),
      "GET /api/books/b1": () => json({ detail: "That book is gone." }, 404),
    });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    await userEvent.click(await screen.findByRole("radio", { name: "In an existing table" }));
    await userEvent.selectOptions(screen.getByLabelText("Book"), "b1");
    expect(await screen.findByRole("alert")).toHaveTextContent("That book is gone.");
  });

  test("a file column with no column of its title is left out until one is chosen", async () => {
    const extra = { columns: [...look.columns, { title: "Notes", kind: "text", samples: ["Hi"] }], rows: 2 };
    open(<CsvImport team={team} books={books} onMade={vi.fn()} />, {
      "POST /api/teams/t1/import/csv/look": () => json(extra),
      "GET /api/books/b1": () => json(planned),
    });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    await userEvent.click(await screen.findByRole("radio", { name: "In an existing table" }));
    await userEvent.selectOptions(screen.getByLabelText("Book"), "b1");
    await userEvent.selectOptions(await screen.findByLabelText("Table"), "t9");
    expect(screen.getByLabelText("Put Notes in")).toHaveValue("");
    expect(screen.getByLabelText("Put Name in")).toHaveValue("c1");
  });

  test("a new file is paired again with the table that is chosen", async () => {
    const other = { columns: [{ title: "name", kind: "text", samples: ["Ben"] }, { title: "due", kind: "date", samples: ["2026-02-03"] }], rows: 1 };
    const into = { into: "existing", table: "t9", columns: [{ from: "name", to: "c1" }, { from: "due", to: "c2" }] };
    open(<CsvImport team={team} books={books} onMade={vi.fn()} />, {
      "POST /api/teams/t1/import/csv/look": [() => json(look), () => json(other)],
      "GET /api/books/b1": () => json(planned),
      [importPath(into)]: () => json({ book_id: "b1", table_id: "t9", rows: 1, left_out: {} }, 201),
    });
    const input = await screen.findByLabelText("CSV file");
    await userEvent.upload(input, file());
    await userEvent.click(await screen.findByRole("radio", { name: "In an existing table" }));
    await userEvent.selectOptions(screen.getByLabelText("Book"), "b1");
    await userEvent.selectOptions(await screen.findByLabelText("Table"), "t9");
    await userEvent.upload(input, new File(["name,due\nBen,2026-02-03\n"], "other.csv", { type: "text/csv" }));
    expect(await screen.findByText("1 row, 2 columns.")).toBeInTheDocument();
    expect(screen.getByLabelText("Put name in")).toHaveValue("c1");
    expect(screen.getByLabelText("Put due in")).toHaveValue("c2");
    await userEvent.click(screen.getByRole("button", { name: "Import the file" }));
    expect(await screen.findByText("Made 1 row.")).toBeInTheDocument();
  });

  test("says why the import failed", async () => {
    const into = { into: "book", title: "people", colour: "blue" };
    open(<CsvImport team={team} books={books} onMade={vi.fn()} />, {
      "POST /api/teams/t1/import/csv/look": () => json(look),
      [importPath(into)]: () => json({ detail: "A team holds 100 books." }, 409),
    });
    await userEvent.upload(await screen.findByLabelText("CSV file"), file());
    await userEvent.click(await screen.findByRole("button", { name: "Import the file" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("A team holds 100 books.");
  });
});
