import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, test } from "vitest";
import { useSummary } from "@/components/tables/use-summary";
import type { TableSummary } from "@/lib/api";
import { json, open } from "./server";

const summary = (total: number): TableSummary => ({ groups: [], more: 0, total });

function SummaryProbe() {
  const [refresh, setRefresh] = useState(0);
  const shown = useSummary("t1", { measures: [{ measure: "count" }] }, refresh);
  return (
    <div>
      <p>{shown.summary ? `total ${shown.summary.total}` : "none"}</p>
      {shown.error && <p role="alert">{shown.error}</p>}
      <button onClick={() => setRefresh(refresh + 1)}>Again</button>
    </div>
  );
}

describe("useSummary keeps only the newest answer", () => {
  test("an older answer that arrives after a newer one does not replace it", async () => {
    const user = userEvent.setup();
    let answerFirst: (value: Response) => void = () => undefined;
    open(<SummaryProbe />, {
      "POST /api/tables/t1/summary": [
        () =>
          new Promise<Response>((resolve) => {
            answerFirst = resolve;
          }),
        () => json(summary(2)),
      ],
    });
    await user.click(await screen.findByRole("button", { name: "Again" }));
    expect(await screen.findByText("total 2")).toBeInTheDocument();
    await act(async () => answerFirst(json(summary(9))));
    expect(screen.getByText("total 2")).toBeInTheDocument();
    expect(screen.queryByText("total 9")).not.toBeInTheDocument();
  });

  test("an older failure that arrives after a newer answer is not shown", async () => {
    const user = userEvent.setup();
    let failFirst: (value: Response) => void = () => undefined;
    open(<SummaryProbe />, {
      "POST /api/tables/t1/summary": [
        () =>
          new Promise<Response>((resolve) => {
            failFirst = resolve;
          }),
        () => json(summary(2)),
      ],
    });
    await user.click(await screen.findByRole("button", { name: "Again" }));
    expect(await screen.findByText("total 2")).toBeInTheDocument();
    await act(async () => failFirst(json({ detail: "That query took too long" }, 422)));
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByText("total 2")).toBeInTheDocument();
  });
});
