import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, test } from "vitest";
import { useRows } from "@/components/tables/use-rows";
import type { TablePage } from "@/lib/api";
import { json, open } from "./server";

const page = (ids: string[]): TablePage => ({ rows: ids.map((id) => ({ id, cells: { c1: `v${id}` } })), total: ids.length, next: null });

function RowsProbe() {
  const [refresh, setRefresh] = useState(0);
  const rows = useRows("t1", {}, "", refresh);
  return (
    <div>
      <p>{rows.rows.map((row) => `${row.id}=${String(row.cells.c1)}`).join(" ")}</p>
      {rows.error && <p role="alert">{rows.error}</p>}
      <button onClick={() => setRefresh(refresh + 1)}>Again</button>
      <button onClick={() => rows.edit([{ id: "r1", cells: { c1: "new" } }], "Saved.")}>Edit</button>
    </div>
  );
}

describe("useRows edits and reads", () => {
  test("an older read that fails after a newer one is not shown", async () => {
    const user = userEvent.setup();
    let failFirst: (value: Response) => void = () => undefined;
    open(<RowsProbe />, {
      "POST /api/tables/t1/query": [
        () =>
          new Promise<Response>((resolve) => {
            failFirst = resolve;
          }),
        () => json(page(["r2"])),
      ],
    });
    await user.click(await screen.findByRole("button", { name: "Again" }));
    expect(await screen.findByText("r2=vr2")).toBeInTheDocument();
    await act(async () => failFirst(json({ detail: "The rows are not here." }, 500)));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByText("r2=vr2")).toBeInTheDocument();
  });

  test("an edit changes the row it is about and leaves the other rows as they are", async () => {
    const user = userEvent.setup();
    open(<RowsProbe />, {
      "POST /api/tables/t1/query": () => json(page(["r1", "r2"])),
      "POST /api/tables/t1/rows/change": () => json([{ id: "r1", cells: { c1: "saved" } }]),
    });
    await screen.findByText("r1=vr1 r2=vr2");
    await user.click(screen.getByRole("button", { name: "Edit" }));
    expect(await screen.findByText("r1=saved r2=vr2")).toBeInTheDocument();
  });

  test("a refused edit gives back the row it is about and leaves the other rows as they are", async () => {
    const user = userEvent.setup();
    open(<RowsProbe />, {
      "POST /api/tables/t1/query": () => json(page(["r1", "r2"])),
      "POST /api/tables/t1/rows/change": () => json({ detail: "Row 1, Name: Too long." }, 422),
    });
    await screen.findByText("r1=vr1 r2=vr2");
    await user.click(screen.getByRole("button", { name: "Edit" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Row 1, Name: Too long.");
    expect(screen.getByText("r1=vr1 r2=vr2")).toBeInTheDocument();
  });
});
