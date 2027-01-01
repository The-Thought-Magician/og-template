import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test } from "vitest";
import Shared from "@/app/shared/view/page";
import type { SharedView } from "@/lib/api";
import { Boundary, config, json, notFoundDigest, open } from "./server";

const on = { "GET /api/config": () => json({ ...config, tables: true }) };
const columns = [
  { id: "c1", title: "Name", kind: "text" as const, options: {} },
  { id: "c3", title: "Due", kind: "date" as const, options: {} },
];
const grid: SharedView = {
  title: "Guests",
  kind: "grid",
  options: {},
  columns,
  rows: [
    { id: "r1", cells: { c1: "Ada", c3: "2026-01-02" } },
    { id: "r2", cells: { c1: "Ben", c3: null } },
  ],
  next: null,
  summary: null,
};
const answer = (view: Partial<SharedView>) => () => json({ ...grid, ...view });

beforeEach(() => {
  window.location.hash = "#token=abc";
});

afterEach(() => {
  window.history.replaceState(null, "", "/");
});

describe("the public view page", () => {
  test("is not there while the feature is off", async () => {
    open(
      <Boundary>
        <Shared />
      </Boundary>,
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("reads the first page with the token, which leaves the address bar, and shows the rows", async () => {
    const calls = open(<Shared />, { ...on, "POST /api/shared/view": answer({}) });
    expect(await screen.findByRole("heading", { name: "Guests" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Due" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "Ada" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "Ben" })).toBeInTheDocument();
    expect(calls.find((call) => call.route === "POST /api/shared/view")?.body).toEqual({ token: "abc", search: null, after: null });
    await waitFor(() => expect(window.location.hash).toBe(""));
  });

  test("says there are no rows when the view has none", async () => {
    open(<Shared />, { ...on, "POST /api/shared/view": answer({ rows: [] }) });
    expect(await screen.findByText("No rows.")).toBeInTheDocument();
  });

  test("searches the public columns from the first page", async () => {
    const calls = open(<Shared />, { ...on, "POST /api/shared/view": answer({}) });
    await screen.findByRole("cell", { name: "Ada" });
    await userEvent.type(screen.getByRole("searchbox", { name: "Search the rows" }), "ben");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    await screen.findByRole("cell", { name: "Ben" });
    const searches = calls.filter((call) => call.route === "POST /api/shared/view");
    expect(searches[searches.length - 1]?.body).toEqual({ token: "abc", search: "ben", after: null });
  });

  test("shows more rows after the cursor, and keeps the rows already shown", async () => {
    const cursor = { sort: [], position: 2, id: "r2" };
    const calls = open(<Shared />, {
      ...on,
      "POST /api/shared/view": [
        answer({ next: cursor }),
        answer({ rows: [{ id: "r3", cells: { c1: "Cara", c3: null } }], next: null }),
      ],
    });
    await userEvent.click(await screen.findByRole("button", { name: "Show more rows" }));
    expect(await screen.findByRole("cell", { name: "Cara" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "Ada" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Show more rows" })).not.toBeInTheDocument();
    const reads = calls.filter((call) => call.route === "POST /api/shared/view");
    expect(reads[1]?.body).toEqual({ token: "abc", search: null, after: cursor });
  });

  test("shows a public person by name, a file as a count of files and a link by its names", async () => {
    const shared = [
      { id: "c1", title: "Name", kind: "text" as const, options: {} },
      { id: "c4", title: "Owner", kind: "person" as const, options: {} },
      { id: "c5", title: "Plans", kind: "file" as const, options: {} },
      { id: "c6", title: "Sites", kind: "link" as const, options: {} },
    ];
    open(<Shared />, {
      ...on,
      "POST /api/shared/view": answer({ columns: shared, rows: [{ id: "r1", cells: { c1: "Ada", c4: "Ada Lovelace", c5: 2, c6: { names: ["Home"], total: 1 } } }] }),
    });
    expect(await screen.findByRole("cell", { name: "Ada Lovelace" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "2 files" })).toBeInTheDocument();
    expect(screen.getByRole("cell", { name: "Home" })).toBeInTheDocument();
    expect(screen.queryByText("Former member")).not.toBeInTheDocument();
  });

  test("says that a view which does not exist, or is switched off, does not exist", async () => {
    open(<Shared />, { ...on, "POST /api/shared/view": () => json({ detail: "That view does not exist." }, 404) });
    expect(await screen.findByRole("alert")).toHaveTextContent("That view does not exist.");
  });

  test("says that the link does not work when it has no token", async () => {
    window.location.hash = "";
    open(<Shared />, on);
    expect(await screen.findByRole("alert")).toHaveTextContent("This link does not work. Ask for a new one.");
  });

  test("shows a board in one list per choice, and the rows with no choice last", async () => {
    const board: SharedView = {
      ...grid,
      kind: "board",
      options: { by: "c2" },
      columns: [...columns, { id: "c2", title: "Status", kind: "choice", options: { choices: [{ id: "s1", name: "To do", colour: "blue" }, { id: "s2", name: "Done", colour: "green" }] } }],
      rows: [
        { id: "r1", cells: { c1: "Ada", c2: "s1" } },
        { id: "r2", cells: { c1: "Ben", c2: null } },
      ],
    };
    open(<Shared />, { ...on, "POST /api/shared/view": answer(board) });
    expect(await screen.findByRole("region", { name: "To do" })).toHaveTextContent("To do (1)");
    expect(screen.getByRole("region", { name: "Done" })).toHaveTextContent("Done (0)");
    expect(screen.getByRole("region", { name: "No choice" })).toHaveTextContent("Ben");
  });

  test("a board with no public choice column shows its rows in one list", async () => {
    open(<Shared />, { ...on, "POST /api/shared/view": answer({ kind: "board", options: {} }) });
    expect(await screen.findByRole("region", { name: "Rows" })).toHaveTextContent("Rows (2)");
  });

  test("shows a calendar by date, and the rows without a date last", async () => {
    open(<Shared />, { ...on, "POST /api/shared/view": answer({ kind: "calendar", options: { date: "c3" } }) });
    expect(await screen.findByText("Ada")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "No date" })).toHaveTextContent("Ben");
  });

  test("a calendar with no public date column lists every row under no date", async () => {
    open(<Shared />, { ...on, "POST /api/shared/view": answer({ kind: "calendar", options: {} }) });
    expect(await screen.findByRole("region", { name: "No date" })).toHaveTextContent("Ada");
  });

  test("shows a gallery as cards, each with its name", async () => {
    open(<Shared />, { ...on, "POST /api/shared/view": answer({ kind: "gallery", options: {} }) });
    expect(await screen.findByText("Ada")).toBeInTheDocument();
    expect(screen.getByText("Ben")).toBeInTheDocument();
  });

  test("shows a chart from its public summary, with its data under a button, and no search", async () => {
    open(<Shared />, {
      ...on,
      "POST /api/shared/view": answer({
        kind: "chart",
        options: { chart: "bar", measure: "count" },
        rows: [],
        summary: { groups: [{ key: null, split: null, values: [2], count: 2 }], more: 0, total: 2 },
      }),
    });
    expect(await screen.findByRole("button", { name: "Show the data as a table" })).toBeInTheDocument();
    expect(screen.queryByRole("searchbox", { name: "Search the rows" })).not.toBeInTheDocument();
  });

  test("says the data of a chart is not public when its summary is not", async () => {
    open(<Shared />, { ...on, "POST /api/shared/view": answer({ kind: "chart", options: {}, rows: [], summary: null }) });
    expect(await screen.findByText("The data of this chart is not public.")).toBeInTheDocument();
  });

  test("says why a view cannot be read, when the reason is not that it is gone", async () => {
    open(<Shared />, { ...on, "POST /api/shared/view": () => json({ detail: "The server is busy." }, 503) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The server is busy.");
  });

  test("a search that fails says why and keeps the rows shown", async () => {
    open(<Shared />, { ...on, "POST /api/shared/view": [answer({}), () => json({ detail: "Search is down." }, 500)] });
    expect(await screen.findByRole("cell", { name: "Ada" })).toBeInTheDocument();
    await userEvent.type(screen.getByRole("searchbox", { name: "Search the rows" }), "Ben");
    await userEvent.click(screen.getByRole("button", { name: "Search" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Search is down.");
    expect(screen.getByRole("cell", { name: "Ada" })).toBeInTheDocument();
  });

  test("a worked-out column is shown as its value", async () => {
    const score = { id: "c4", title: "Score", kind: "formula" as const, options: { result: "number" } };
    open(<Shared />, {
      ...on,
      "POST /api/shared/view": answer({ columns: [...columns, score], rows: [{ id: "r1", cells: { c1: "Ada", c3: null, c4: 4 } }] }),
    });
    expect(await screen.findByRole("cell", { name: "4" })).toBeInTheDocument();
    expect(screen.getByRole("columnheader", { name: "Score" })).toBeInTheDocument();
  });

  test("a view with no public column still shows its rows as empty cards", async () => {
    open(<Shared />, { ...on, "POST /api/shared/view": answer({ kind: "gallery", options: {}, columns: [], rows: [{ id: "r9", cells: {} }] }) });
    expect(await screen.findByRole("listitem")).toBeInTheDocument();
    expect(screen.getAllByRole("listitem")).toHaveLength(1);
  });

  test("a calendar lists its dated rows from the earliest date", async () => {
    open(
      <Shared />,
      {
        ...on,
        "POST /api/shared/view": answer({
          kind: "calendar",
          options: { date: "c3" },
          rows: [
            { id: "r1", cells: { c1: "Ada", c3: "2026-03-02" } },
            { id: "r2", cells: { c1: "Ben", c3: "2026-01-02" } },
          ],
        }),
      },
    );
    await screen.findByText("Ben");
    expect(screen.getAllByText(/^(Ada|Ben)$/).map((node) => node.textContent)).toEqual(["Ben", "Ada"]);
  });
});
