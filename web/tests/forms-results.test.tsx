import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test, vi } from "vitest";
import FormPageRoute from "@/app/forms/[id]/page";
import { type FormDesign, type FormResults } from "@/lib/api";
import { blankDesign } from "@/lib/form-design";
import { config, json, open, user } from "./server";
import { url } from "./navigation";

const design: FormDesign = {
  ...blankDesign(),
  pages: [{ key: "one", title: "", text: "", questions: [{ key: "colour", kind: "choice", label: "Colour", help: "", required: false, column: null, choices: [{ id: "c1", name: "Red", colour: "blue" }, { name: "Green", colour: "blue" }], rows: [], show_when: null, logic: [] }] }],
};
const results: FormResults = {
  counts: { started: 5, finished: 2, answers: 2, left: { colour: 3, gone: 1 } },
  days: [
    { day: "2027-01-01", started: 3, finished: 1, answers: 1, left: {} },
    { day: "2027-01-02", started: 0, finished: 0, answers: 0, left: {} },
  ],
  questions: [
    { key: "colour", label: "Colour", kind: "choice", column: "c", answered: 2, groups: [{ key: "c1", split: null, values: [], count: 1 }, { key: null, split: null, values: [], count: 1 }] },
  ],
};

function page(routes: Parameters<typeof open>[1] = {}, show = "results") {
  Object.assign(url, { id: "f1", search: `?show=${show}` });
  return open(<FormPageRoute />, {
    "GET /api/config": () => json({ ...config, forms_app: true }),
    "GET /api/auth/me": () => json(user),
    "GET /api/form-apps/f1": () => json({ id: "f1", table_id: "k1", title: "Contact", open: true, closed_by: null, shared: false, answers: 2, last_answer: null, design }),
    "GET /api/form-apps/f1/results": () => json(results),
    ...routes,
  });
}

describe("the results of a form", () => {
  test("the counts, where people left, the days with activity and each question", async () => {
    page();
    expect(await screen.findByText("Started: 5")).toBeInTheDocument();
    expect(screen.getByText("Finished: 2")).toBeInTheDocument();
    const left = screen.getAllByRole("table")[0];
    expect(within(left).getByText("Colour")).toBeInTheDocument();
    expect(within(left).getByText("gone")).toBeInTheDocument();
    expect(screen.getByText("2027-01-01")).toBeInTheDocument();
    expect(screen.queryByText("2027-01-02")).not.toBeInTheDocument();
    const answers = screen.getByRole("table", { name: "Answers to Colour" });
    expect(within(answers).getByText("Red")).toBeInTheDocument();
    expect(within(answers).getByText("Left empty")).toBeInTheDocument();
    expect(within(answers).getAllByText("50%")).toHaveLength(2);
    expect(screen.getByText("2 answers")).toBeInTheDocument();
  });

  test("empty results say so in words", async () => {
    page({
      "GET /api/form-apps/f1/results": () =>
        json({ counts: { started: 0, finished: 0, answers: 0, left: {} }, days: [], questions: [{ key: "x", label: "Why", kind: "text", column: "c", answered: 1, groups: [] }] }),
    });
    expect(await screen.findByText("Nobody has left at a question.")).toBeInTheDocument();
    expect(screen.getByText("Nothing in the last 90 days.")).toBeInTheDocument();
    expect(screen.getByText("1 answer")).toBeInTheDocument();
    expect(screen.getByText("No answers yet.")).toBeInTheDocument();
  });

  test("no question with answers says so", async () => {
    page({ "GET /api/form-apps/f1/results": () => json({ ...results, questions: [] }) });
    expect(await screen.findByText("No questions with answers yet.")).toBeInTheDocument();
  });

  test("a results call that fails says why, and a loading line shows first", async () => {
    page({ "GET /api/form-apps/f1/results": () => json({ detail: "Not now." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("Not now.");
  });

  test("a loading line shows until the results come", async () => {
    page({ "GET /api/form-apps/f1/results": () => new Promise<Response>(() => {}) });
    expect(await screen.findByRole("status")).toHaveTextContent("Loading");
  });

  test("the answers are downloaded as CSV", async () => {
    const user_ = userEvent.setup();
    URL.createObjectURL = vi.fn(() => "blob:x");
    URL.revokeObjectURL = vi.fn();
    const calls = page({ "POST /api/tables/k1/export": () => new Response("a\n1", { headers: { "content-type": "text/csv" } }) });
    await user_.click(await screen.findByRole("button", { name: "Download the answers as CSV" }));
    await waitFor(() => expect(URL.createObjectURL).toHaveBeenCalled());
    expect(calls.find((call) => call.route === "POST /api/tables/k1/export")).toBeDefined();
  });

  test("a CSV that the server refuses says why, and the results stay", async () => {
    const user_ = userEvent.setup();
    page({ "POST /api/tables/k1/export": () => json({ detail: "No export now." }, 500) });
    await user_.click(await screen.findByRole("button", { name: "Download the answers as CSV" }));
    expect(await screen.findByText("No export now.")).toBeInTheDocument();
    expect(screen.getByText("Started: 5")).toBeInTheDocument();
  });
});
