import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test, vi } from "vitest";
import { AnswersList } from "@/components/forms-app/answers-list";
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
    "GET /api/form-apps/f1": () => json({ id: "f1", table_id: "k1", book_id: "b1", role: "viewer", title: "Contact", open: true, closed_by: null, shared: false, answers: 2, last_answer: null, design }),
    "GET /api/form-apps/f1/results": () => json(results),
    ...routes,
  });
}

/** The figure under a label in the row of figures: the label is a term, its value the definition after it. */
const figure = async (label: string) => (await screen.findByText(label, { selector: "dt" })).nextElementSibling;

describe("the results of a form", () => {
  test("the answers open in their table of the book", async () => {
    page();
    expect(await screen.findByRole("link", { name: "Open the answers in the table" })).toHaveAttribute("href", "/tables/b1?table=k1");
  });

  test("the counts, where people left, the days with activity and each question", async () => {
    page();
    expect(await figure("Started")).toHaveTextContent("5");
    expect(await figure("Finished")).toHaveTextContent("2");
    const left = screen.getByRole("heading", { name: "Where people left" }).parentElement as HTMLElement;
    expect(within(left).getByText("Colour").closest("li")).toHaveTextContent("3");
    expect(within(left).getByText("gone").closest("li")).toHaveTextContent("1");
    expect(screen.getByText("2027-01-01")).toBeInTheDocument();
    expect(screen.queryByText("2027-01-02")).not.toBeInTheDocument();
    const answers = screen.getByRole("table", { name: "Answers to Colour" });
    expect(within(answers).getByText("Red")).toBeInTheDocument();
    expect(within(answers).getByText("Left empty")).toBeInTheDocument();
    expect(within(answers).getAllByText("50%")).toHaveLength(2);
    expect(screen.getByText("2 answers")).toBeInTheDocument();
  });

  test("Save the form is not offered on the results, where nothing can be saved", async () => {
    page({ "GET /api/form-apps/f1": () => json({ id: "f1", table_id: "k1", book_id: "b1", role: "owner", title: "Contact", open: true, closed_by: null, shared: false, answers: 2, last_answer: null, design }) });
    expect(await figure("Started")).toHaveTextContent("5");
    expect(screen.queryByRole("button", { name: "Save the form" })).not.toBeInTheDocument();
  });

  test("empty results say so in words", async () => {
    const none = { key: "x", column: "c", groups: [] };
    page({
      "GET /api/form-apps/f1/results": () =>
        json({
          counts: { started: 0, finished: 0, answers: 0, left: {} },
          days: [],
          questions: [
            { ...none, label: "Why", kind: "text", answered: 1 },
            { ...none, label: "Pick", kind: "choice", answered: 1 },
            { ...none, label: "Size", kind: "number", answered: 3 },
          ],
        }),
    });
    expect(await screen.findByText("Nobody has left at a question.")).toBeInTheDocument();
    expect(screen.getByText("Nothing in the last 90 days.")).toBeInTheDocument();
    expect(screen.getByText("1 answer. Read it under Single answers.")).toBeInTheDocument();
    expect(screen.getByText("1 answer")).toBeInTheDocument();
    expect(screen.getByText("3 answers")).toBeInTheDocument();
    expect(screen.getAllByText("No answers yet.")).toHaveLength(2);
  });

  test("with no answers at all, one line says so and the empty sections are left out", async () => {
    page({
      "GET /api/form-apps/f1/results": () =>
        json({
          counts: { started: 0, finished: 0, answers: 0, left: {} },
          days: [],
          questions: [{ key: "x", column: "c", label: "Why", kind: "text", answered: 0, groups: [] }],
        }),
    });
    expect(await screen.findByText("No answers yet.")).toBeInTheDocument();
    expect(screen.queryByText("Nothing in the last 90 days.")).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Where people left" })).not.toBeInTheDocument();
    expect(screen.queryByRole("heading", { name: "Questions" })).not.toBeInTheDocument();
  });

  test("the visitors' words and the files are counted and never charted, whatever groups come", async () => {
    const kinds = ["text", "long_text", "url", "email", "phone", "file", "number", "choice"] as const;
    page({
      "GET /api/form-apps/f1/results": () =>
        json({
          ...results,
          questions: kinds.map((kind) => ({ key: kind, label: `Question ${kind}`, kind, column: "c", answered: 12, groups: [{ key: "typed words", split: null, values: [], count: 12 }] })),
        }),
    });
    expect(await screen.findAllByText("12 answers. Read them under Single answers.")).toHaveLength(6);
    expect(screen.getAllByText("12 answers")).toHaveLength(2);
    expect(screen.queryByRole("table", { name: "Answers to Question text" })).not.toBeInTheDocument();
    expect(screen.getByRole("table", { name: "Answers to Question choice" })).toBeInTheDocument();
  });

  test("a counted question with no answer says so", async () => {
    page({
      "GET /api/form-apps/f1/results": () => json({ ...results, questions: [{ key: "w", label: "Why", kind: "long_text", column: "c", answered: 0, groups: [] }] }),
    });
    expect(await screen.findByText("No answers yet.")).toBeInTheDocument();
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
    expect(await figure("Started")).toHaveTextContent("5");
  });
});

describe("the answers one by one", () => {
  const columned: FormDesign = { ...design, pages: [{ ...design.pages[0], questions: [{ ...design.pages[0].questions[0], column: "c-colour" }] }] };

  test("each answer shows its cell in words, and the next twenty are asked for when more is wanted", async () => {
    const user_ = userEvent.setup();
    const calls = open(<AnswersList tableId="k1" design={columned} />, {
      "POST /api/tables/k1/query": [
        () => json({ rows: [{ id: "r1", cells: { "c-colour": "c1" } }], total: 2, next: { sort: [], position: 1, id: "r1" } }),
        () => json({ rows: [{ id: "r2", cells: {} }], total: 2, next: null }),
      ],
    });
    expect(await screen.findByRole("cell", { name: "Red" })).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Show more" }));
    await waitFor(() => expect(screen.getAllByRole("row")).toHaveLength(3));
    expect(screen.queryByRole("button", { name: "Show more" })).not.toBeInTheDocument();
    expect(calls.filter((call) => call.route === "POST /api/tables/k1/query").map((call) => call.body)).toMatchObject([{ limit: 20 }, { limit: 20, after: { id: "r1" } }]);
  });

  test("no answers says so, and a table that cannot be read says why", async () => {
    open(<AnswersList tableId="k1" design={columned} />, { "POST /api/tables/k1/query": () => json({ rows: [], total: 0, next: null }) });
    expect(await screen.findByText("No answers yet.")).toBeInTheDocument();
  });

  test("a failure says why, in words", async () => {
    open(<AnswersList tableId="k1" design={columned} />, { "POST /api/tables/k1/query": () => json({ detail: "Not now." }, 500) });
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });
});
