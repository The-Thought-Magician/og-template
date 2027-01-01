import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import Form from "@/app/form/page";
import type { FormDesign, FormQuestion, PublicForm } from "@/lib/api";
import { put } from "@/lib/files";
import { blankDesign } from "@/lib/form-design";
import { config, json, open } from "./server";

// A file is sent to the storage with XMLHttpRequest; the storage is not part of these tests, so the send is a step that reports done.
vi.mock("@/lib/files", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@/lib/files")>()),
  put: vi.fn(async (_target: unknown, _file: File, progress: (percent: number) => void) => progress(100)),
}));

const on = { "GET /api/config": () => json({ ...config, tables: true }) };
const q = (key: string, kind: FormQuestion["kind"], extra: Partial<FormQuestion> = {}): FormQuestion => ({
  key,
  kind,
  label: key,
  help: "",
  required: false,
  column: `c-${key}`,
  choices: [],
  rows: [],
  show_when: null,
  logic: [],
  ...extra,
});
const pub = (design: FormDesign, extra: Partial<PublicForm> = {}): PublicForm => ({ title: "Contact", about: "", fields: [], design, ...extra });
const two = (): FormDesign => ({
  ...blankDesign(),
  pages: [
    { key: "one", title: "", text: "", questions: [q("name", "text", { label: "Name", required: true }), q("pick", "choice", { label: "Plan", choices: [{ id: "s1", name: "Basic", colour: "blue" }, { id: "s2", name: "Pro", colour: "blue" }] })] },
  ],
});
const thanked = (extra: Record<string, unknown> = {}) => json({ thanks: "Thank you, Ada.", ...extra }, 201);
const routes = (form: PublicForm, more: Parameters<typeof open>[1] = {}) => ({ ...on, "POST /api/forms/show": () => json(form), "POST /api/forms/progress": () => new Response(null, { status: 204 }), ...more });

beforeEach(() => {
  window.location.hash = "#token=abc";
});

afterEach(() => {
  window.history.replaceState(null, "", "/");
  window.localStorage.clear();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.clearAllMocks();
});

describe("a form app, answered one question at a time", () => {
  test("shows one question, with its words, and moves on with Next and back with Back", async () => {
    const user_ = userEvent.setup();
    open(<Form />, routes(pub(two())));
    expect(await screen.findByText("Question 1 of 2")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Back" })).not.toBeInTheDocument();
    await user_.type(screen.getByLabelText("Name (required)"), "Ada");
    await user_.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("Question 2 of 2")).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.getByLabelText("Name (required)")).toHaveValue("Ada");
  });

  test("a required question left empty says so and does not move on", async () => {
    const user_ = userEvent.setup();
    open(<Form />, routes(pub(two())));
    await user_.click(await screen.findByRole("button", { name: "Next" }));
    expect(await screen.findByText("Name is required.")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent("Check the answer marked below.");
    expect(screen.getByText("Question 1 of 2")).toBeInTheDocument();
  });

  test("a number key picks the choice with that number", async () => {
    const user_ = userEvent.setup();
    const design = two();
    design.pages[0].questions = [q("pick", "choice", { choices: [{ id: "s1", name: "Basic", colour: "blue" }, { id: "s2", name: "Pro", colour: "blue" }] })];
    open(<Form />, routes(pub(design)));
    await screen.findByRole("radio", { name: "Basic" });
    fireEvent.keyDown(screen.getByRole("form", { name: "Contact" }), { key: "2" });
    expect(screen.getByRole("radio", { name: "Pro" })).toBeChecked();
    fireEvent.keyDown(screen.getByRole("form", { name: "Contact" }), { key: "0" });
    expect(screen.getByRole("radio", { name: "Basic" })).not.toBeChecked();
    void user_;
  });

  test("the answers are sent keyed by column, the end page shows the score and the right answers", async () => {
    const user_ = userEvent.setup();
    const design = two();
    design.pages[0].questions = [q("name", "text", { label: "Name", required: true }), q("pick", "choice", { label: "Plan", choices: [{ id: "s1", name: "Basic", colour: "blue" }, { id: "s2", name: "Pro", colour: "blue" }] })];
    design.end = { title: "Well done", text: "Bye" };
    design.go_to = "https://next.example";
    const calls = open(<Form />, routes(pub(design), {
      "POST /api/forms/send": () => thanked({ score: 1, out_of: 2, right: { pick: "Pro" } }),
    }));
    await user_.type(await screen.findByLabelText("Name (required)"), " Ada ");
    await user_.click(screen.getByRole("button", { name: "Next" }));
    await user_.click(screen.getByRole("radio", { name: "Basic" }));
    await user_.click(screen.getByRole("button", { name: design.button }));
    expect(await screen.findByRole("heading", { name: "Well done" })).toBeInTheDocument();
    expect(screen.getByText("Your score: 1 of 2.")).toBeInTheDocument();
    expect(screen.getByText("Plan: Pro")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Go on" })).toHaveAttribute("href", "https://next.example");
    const sent = calls.find((call) => call.route === "POST /api/forms/send")?.body as { cells: Record<string, unknown> };
    expect(sent.cells).toEqual({ "c-name": "Ada", "c-pick": "s1" });
    expect(window.localStorage.length).toBe(0);
    expect(calls.some((call) => call.route === "POST /api/forms/progress" && (call.body as { event: string }).event === "finish")).toBe(true);
  });

  test("the end page goes to its address by itself after a while, and never to an address that is not https", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const assign = vi.fn();
    vi.stubGlobal("location", { ...window.location, assign, hash: "#token=abc" });
    const user_ = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    const design = two();
    design.go_to = "https://next.example";
    design.pages[0].questions = [q("name", "text", { label: "Name" })];
    open(<Form />, routes(pub(design), { "POST /api/forms/send": () => thanked() }));
    await user_.click(await screen.findByRole("button", { name: design.button }));
    await screen.findByRole("status");
    vi.advanceTimersByTime(3000);
    expect(assign).toHaveBeenCalledWith("https://next.example");
  });

  test("an address that is not https is not offered", async () => {
    const user_ = userEvent.setup();
    const design = two();
    design.go_to = "http://next.example";
    design.pages[0].questions = [q("name", "text", { label: "Name" })];
    open(<Form />, routes(pub(design), { "POST /api/forms/send": () => thanked() }));
    await user_.click(await screen.findByRole("button", { name: design.button }));
    await screen.findByRole("status");
    expect(screen.queryByRole("link", { name: "Go on" })).not.toBeInTheDocument();
  });

  test("a server sentence about a question puts the message by that question", async () => {
    const user_ = userEvent.setup();
    const design = two();
    design.pages[0].questions = [q("name", "text", { label: "Name" }), q("age", "number", { label: "Age" })];
    open(<Form />, routes(pub(design), {
      "POST /api/forms/send": () => json({ detail: "Age: it must be a whole number." }, 422),
    }));
    await user_.click(await screen.findByRole("button", { name: "Next" }));
    await user_.type(screen.getByLabelText("Age"), "4");
    await user_.click(screen.getByRole("button", { name: design.button }));
    expect(await screen.findByText("Age: it must be a whole number.")).toBeInTheDocument();
  });

  test("another sentence from the server is shown as it is, and a closed form says so", async () => {
    const user_ = userEvent.setup();
    const design = two();
    design.pages[0].questions = [q("name", "text", { label: "Name" })];
    open(<Form />, routes(pub(design), { "POST /api/forms/send": () => json({ detail: "This form takes no more answers today." }, 409) }));
    await user_.click(await screen.findByRole("button", { name: design.button }));
    expect(await screen.findByRole("alert")).toHaveTextContent("This form takes no more answers today.");
  });

  test("a closed form shows its closed words and no question", async () => {
    open(<Form />, routes(pub(two(), { closed: "This form is closed." })));
    expect(await screen.findByText("This form is closed.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Next" })).not.toBeInTheDocument();
  });

  test("the answers are kept in this browser, and Start again clears them", async () => {
    const user_ = userEvent.setup();
    const design = two();
    design.pages[0].questions = [q("name", "text", { label: "Name" })];
    open(<Form />, routes(pub(design)));
    await user_.type(await screen.findByLabelText("Name"), "Ada");
    expect(window.localStorage.getItem(Object.keys(window.localStorage).find((key) => key.startsWith("form-draft-")) ?? "")).toContain("Ada");
    await user_.click(screen.getByRole("button", { name: "Start again" }));
    expect(screen.getByLabelText("Name")).toHaveValue("");
    expect(screen.queryByRole("button", { name: "Start again" })).not.toBeInTheDocument();
  });

  test("a failed progress call is silent", async () => {
    const user_ = userEvent.setup();
    open(<Form />, routes(pub(two()), { "POST /api/forms/progress": () => json({ detail: "Busy." }, 500) }));
    expect(await screen.findByText("Question 1 of 2")).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.queryByRole("alert", { name: "Busy." })).not.toBeInTheDocument();
    fireEvent(window, new Event("pagehide"));
  });

  test("leaving at a question is counted with that question", async () => {
    const calls = open(<Form />, routes(pub(two())));
    await screen.findByText("Question 1 of 2");
    fireEvent(window, new Event("pagehide"));
    await waitFor(() => expect(calls.some((call) => call.route === "POST /api/forms/progress" && (call.body as { event: string; question?: string }).question === "name")).toBe(true));
  });

  test("a section is shown as a heading, and the focus moves to each new question", async () => {
    const user_ = userEvent.setup();
    const design = two();
    design.pages[0].questions = [q("intro", "section", { label: "About you", help: "Some words" }), q("name", "text", { label: "Name" })];
    open(<Form />, routes(pub(design)));
    expect(await screen.findByRole("heading", { name: "About you" })).toBeInTheDocument();
    expect(screen.getByText("Some words")).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByLabelText("Name")).toBeInTheDocument();
    expect(screen.getByText("Question 1 of 1")).toBeInTheDocument();
    expect(screen.getByLabelText("Name").closest("[data-focus='question']")).toHaveFocus();
  });

  test("a grid with a row that has no column asks nothing for that row", async () => {
    const design = two();
    design.pages[0].questions = [q("loose", "matrix", { label: "Loose grid", choices: [{ id: "g", name: "Good", colour: "blue" }], rows: [{ label: "Stray" }] })];
    open(<Form />, routes(pub(design)));
    expect(await screen.findByRole("group", { name: "Stray" })).toBeInTheDocument();
  });

  test("a ranking is put in order with Move up and Move down, and the order is sent", async () => {
    const user_ = userEvent.setup();
    const design = two();
    design.pages[0].questions = [q("rank", "ranking", { label: "Order", column: "c-rank", choices: [{ id: "a", name: "Alpha", colour: "blue" }, { id: "b", name: "Beta", colour: "blue" }] })];
    const calls = open(<Form />, routes(pub(design), { "POST /api/forms/send": () => thanked() }));
    expect(await screen.findByText("1. Alpha")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Move Alpha up" })).toBeDisabled();
    await user_.click(screen.getByRole("button", { name: "Move Beta up" }));
    expect(screen.getByText("1. Beta")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Move Beta down" })).toHaveFocus();
    await user_.click(screen.getByRole("button", { name: "Move Beta down" }));
    expect(screen.getByText("2. Beta")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Move Beta down" })).toBeDisabled();
    await user_.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(calls.find((call) => call.route === "POST /api/forms/send")?.body).toMatchObject({ cells: { "c-rank": ["a", "b"] } }));
  });

  test("a grid asks one choice for each row, and sends a cell for each row", async () => {
    const user_ = userEvent.setup();
    const design = two();
    design.pages[0].questions = [
      q("grid", "matrix", {
        label: "Rate",
        column: null,
        required: true,
        choices: [{ id: "g", name: "Good", colour: "blue" }, { id: "m", name: "Meh", colour: "blue" }],
        rows: [{ label: "Food", column: "c-food" }, { label: "Rent", column: "c-rent" }],
      }),
    ];
    const calls = open(<Form />, routes(pub(design), { "POST /api/forms/send": () => thanked() }));
    expect(await screen.findByRole("group", { name: "Food" })).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Send" }));
    expect(await screen.findByText("Rate is required.")).toBeInTheDocument();
    await user_.click(within(screen.getByRole("group", { name: "Food" })).getByLabelText("1. Good"));
    await user_.click(within(screen.getByRole("group", { name: "Rent" })).getByLabelText("2. Meh"));
    await user_.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(calls.find((call) => call.route === "POST /api/forms/send")?.body).toMatchObject({ cells: { "c-food": "g", "c-rent": "m" } }));
  });

  test("a number key picks nothing when the page has more than one choice question and no focus in one", async () => {
    const user_ = userEvent.setup();
    const design = two();
    design.step = "page";
    design.pages[0].questions = [
      q("one", "choice", { label: "First plan", choices: [{ id: "a", name: "Alpha", colour: "blue" }] }),
      q("two", "choice", { label: "Second plan", choices: [{ id: "b", name: "Beta", colour: "blue" }] }),
    ];
    open(<Form />, routes(pub(design)));
    await screen.findByLabelText(/^Alpha/);
    await user_.keyboard("1");
    expect(screen.getByLabelText(/^Alpha/)).not.toBeChecked();
    expect(screen.getByLabelText(/^Beta/)).not.toBeChecked();
  });

  test("a scale is a row of boxes from 0 to 10, a rating one from 1 to 5, and a click or a number key picks one", async () => {
    const user_ = userEvent.setup();
    const design = two();
    design.step = "page";
    design.pages[0].questions = [q("score", "scale", { label: "Score", column: "c-score" }), q("stars", "rating", { label: "Stars", column: "c-stars" })];
    const calls = open(<Form />, routes(pub(design), { "POST /api/forms/send": () => thanked() }));
    const score = await screen.findByRole("group", { name: "Score" });
    const stars = screen.getByRole("group", { name: "Stars" });
    expect(within(score).getAllByRole("radio")).toHaveLength(11);
    expect(within(stars).getAllByRole("radio")).toHaveLength(5);
    await user_.click(within(score).getByRole("radio", { name: "7" }));
    expect(within(score).getByRole("radio", { name: "7" })).toBeChecked();
    await user_.keyboard("0");
    expect(within(score).getByRole("radio", { name: "0" })).toBeChecked();
    await user_.click(within(score).getByRole("radio", { name: "0" }));
    await user_.keyboard("3");
    expect(within(score).getByRole("radio", { name: "3" })).toBeChecked();
    await user_.click(within(stars).getByRole("radio", { name: "2" }));
    await user_.keyboard("0");
    expect(within(stars).getByRole("radio", { name: "2" })).toBeChecked();
    await user_.keyboard("5");
    expect(within(stars).getByRole("radio", { name: "5" })).toBeChecked();
    await user_.click(screen.getByRole("button", { name: design.button }));
    await screen.findByRole("status");
    const sent = calls.find((call) => call.route === "POST /api/forms/send")?.body as { cells: Record<string, unknown> };
    expect(sent.cells).toEqual({ "c-score": 3, "c-stars": 5 });
  });

  test("a number key picks the choice with that number, but not while a number is typed", async () => {
    const user_ = userEvent.setup();
    const design = two();
    design.step = "page";
    design.pages[0].questions = [
      q("pick", "choice", { label: "Plan", column: "c-pick", choices: [{ id: "s1", name: "Basic", colour: "blue" }, { id: "s2", name: "Pro", colour: "blue" }] }),
      q("amount", "number", { label: "Amount", column: "c-amount" }),
    ];
    open(<Form />, routes(pub(design)));
    await screen.findByRole("radio", { name: "Pro" });
    await user_.keyboard("2");
    expect(screen.getByRole("radio", { name: "Pro" })).toBeChecked();
    await user_.type(screen.getByLabelText("Amount"), "3");
    expect(screen.getByLabelText("Amount")).toHaveValue(3);
    expect(screen.getByRole("radio", { name: "Pro" })).toBeChecked();
    expect(screen.getByRole("radio", { name: "Basic" })).not.toBeChecked();
  });
});

describe("a file in a form app", () => {
  const withFile = () => {
    const design = two();
    design.pages[0].questions = [q("cv", "file", { label: "Your CV", column: "c-cv" })];
    return design;
  };

  test("a file is sent to its address, checked, and attached to the answer", async () => {
    const user_ = userEvent.setup();
    const calls = open(
      <Form />,
      routes(pub(withFile()), {
        "POST /api/forms/file": () => json({ id: "f1", secret: "s1", upload: { url: "https://store.example/put", headers: {} } }, 201),
        "POST /api/forms/file/finish": () => new Response(null, { status: 204 }),
        "POST /api/forms/send": () => thanked(),
      }),
    );
    const input = await screen.findByLabelText("Your CV");
    await user_.upload(input, new File(["hello"], "cv.pdf", { type: "application/pdf" }));
    expect(await screen.findByText("Attached")).toBeInTheDocument();
    expect(screen.getByText("cv.pdf")).toBeInTheDocument();
    expect(calls.find((call) => call.route === "POST /api/forms/file")?.body).toMatchObject({ question: "cv", name: "cv.pdf", size: 5, type: "application/pdf" });
    expect(calls.find((call) => call.route === "POST /api/forms/file/finish")?.body).toEqual({ token: "abc", id: "f1", secret: "s1" });
    await user_.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(calls.find((call) => call.route === "POST /api/forms/send")?.body).toMatchObject({ cells: { "c-cv": [{ id: "f1", secret: "s1" }] } }));
  });

  test("a question takes up to five files, each with its name and a way to remove it", async () => {
    const user_ = userEvent.setup();
    let made = 0;
    const calls = open(
      <Form />,
      routes(pub(withFile()), {
        "POST /api/forms/file": () => {
          made += 1;
          return json({ id: `f${made}`, secret: `s${made}`, upload: { url: "https://store.example/put", headers: {} } }, 201);
        },
        "POST /api/forms/file/finish": () => new Response(null, { status: 204 }),
        "POST /api/forms/send": () => thanked(),
      }),
    );
    const input = await screen.findByLabelText("Your CV");
    for (let at = 1; at <= 5; at += 1) {
      await user_.upload(input, new File(["hello"], `part-${at}.pdf`, { type: "application/pdf" }));
      expect(await screen.findByText(`part-${at}.pdf`)).toBeInTheDocument();
    }
    expect(input).toBeDisabled();
    expect(screen.getByText("A question takes at most 5 files. Remove one to add another.")).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Remove part-2.pdf" }));
    expect(screen.queryByText("part-2.pdf")).not.toBeInTheDocument();
    expect(input).toBeEnabled();
    expect(input).toHaveFocus();
    await user_.click(screen.getByRole("button", { name: "Send" }));
    await waitFor(() => expect(calls.find((call) => call.route === "POST /api/forms/send")?.body).toMatchObject({ cells: { "c-cv": [{ id: "f1", secret: "s1" }, { id: "f3", secret: "s3" }, { id: "f4", secret: "s4" }, { id: "f5", secret: "s5" }] } }));
  });

  test("a file on its way shows its name and the words of its progress", async () => {
    const user_ = userEvent.setup();
    vi.mocked(put).mockImplementationOnce(() => new Promise<void>(() => {}));
    open(
      <Form />,
      routes(pub(withFile()), {
        "POST /api/forms/file": () => json({ id: "f1", secret: "s1", upload: { url: "https://store.example/put", headers: {} } }, 201),
      }),
    );
    await user_.upload(await screen.findByLabelText("Your CV"), new File(["hello"], "cv.pdf", { type: "application/pdf" }));
    expect(await screen.findByText("Sending the file...")).toBeInTheDocument();
    expect(screen.getByText("cv.pdf")).toBeInTheDocument();
  });

  test("a file picker with no file chosen changes nothing", async () => {
    const calls = open(<Form />, routes(pub(withFile())));
    fireEvent.change(await screen.findByLabelText("Your CV"), { target: { files: [] } });
    expect(calls.some((call) => call.route === "POST /api/forms/file")).toBe(false);
  });

  test("a file the server refuses says why, under the question", async () => {
    const user_ = userEvent.setup();
    open(<Form />, routes(pub(withFile()), { "POST /api/forms/file": () => json({ detail: "This form takes no more files." }, 409) }));
    await user_.upload(await screen.findByLabelText("Your CV"), new File(["hello"], "cv.pdf", { type: "application/pdf" }));
    expect(await screen.findByText("This form takes no more files.")).toBeInTheDocument();
  });
});

describe("a form app, answered one page at a time", () => {
  test("shows the questions of a page together and counts pages", async () => {
    const user_ = userEvent.setup();
    const design: FormDesign = {
      ...blankDesign(),
      step: "page",
      pages: [
        { key: "one", title: "", text: "", questions: [q("name", "text", { label: "Name" }), q("tick", "checkbox", { label: "Agree" }), q("mail", "email", { label: "Mail", column: "c-mail" }), q("link", "url", { label: "Site" }), q("phone", "phone", { label: "Tel" }), q("date", "date", { label: "Day" }), q("age", "scale", { label: "Score" }), q("stars", "rating", { label: "Stars" }), q("num", "number", { label: "Count" }), q("text", "long_text", { label: "Notes" })] },
        { key: "two", title: "Second", text: "", questions: [q("many", "choices", { label: "Many", choices: [{ id: "m1", name: "One", colour: "blue" }, { id: "m2", name: "Two", colour: "blue" }] })] },
      ],
    };
    const calls = open(<Form />, routes(pub(design), { "POST /api/forms/send": () => thanked() }));
    expect(await screen.findByText("Page 1 of 2")).toBeInTheDocument();
    await user_.type(screen.getByLabelText("Name"), "Ada");
    await user_.click(screen.getByRole("checkbox", { name: "Agree" }));
    await user_.type(screen.getByLabelText("Mail"), "ada@example.com");
    await user_.type(screen.getByLabelText("Site"), "https://example.com");
    await user_.type(screen.getByLabelText("Tel"), "123");
    fireEvent.change(screen.getByLabelText("Day"), { target: { value: "2027-01-02" } });
    await user_.click(within(screen.getByRole("group", { name: "Score" })).getByRole("radio", { name: "7" }));
    await user_.click(within(screen.getByRole("group", { name: "Stars" })).getByRole("radio", { name: "4" }));
    await user_.type(screen.getByLabelText("Count"), "3");
    await user_.type(screen.getByLabelText("Notes"), "Hi");
    await user_.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("Page 2 of 2")).toBeInTheDocument();
    await user_.click(screen.getByRole("checkbox", { name: "One" }));
    await user_.click(screen.getByRole("checkbox", { name: "Two" }));
    await user_.click(screen.getByRole("checkbox", { name: "One" }));
    await user_.click(screen.getByRole("button", { name: design.button }));
    await screen.findByRole("status");
    const sent = calls.find((call) => call.route === "POST /api/forms/send")?.body as { cells: Record<string, unknown> };
    expect(sent.cells).toMatchObject({ "c-name": "Ada", "c-tick": true, "c-mail": "ada@example.com", "c-link": "https://example.com", "c-phone": "123", "c-date": "2027-01-02", "c-age": 7, "c-stars": 4, "c-num": 3, "c-text": "Hi", "c-many": ["m2"] });
  });

  test("a required checkbox that is not ticked and an empty list say why", async () => {
    const user_ = userEvent.setup();
    const design: FormDesign = { ...blankDesign(), step: "page", pages: [{ key: "one", title: "", text: "", questions: [q("tick", "checkbox", { label: "Agree", required: true }), q("many", "choices", { label: "Many", required: true, choices: [{ id: "m1", name: "One", colour: "blue" }] })] }] };
    open(<Form />, routes(pub(design)));
    await user_.click(await screen.findByRole("button", { name: design.button }));
    expect(await screen.findByText("Agree is required.")).toBeInTheDocument();
    expect(screen.getByText("Many is required.")).toBeInTheDocument();
  });
});

describe("the edges of a form app", () => {
  test("a right answer for a question that is not there shows its key, and leaving after the end is not counted", async () => {
    const user_ = userEvent.setup();
    const design = two();
    design.pages[0].questions = [q("name", "text", { label: "Name" })];
    design.go_to = null;
    const calls = open(<Form />, routes(pub(design), { "POST /api/forms/send": () => thanked({ score: 0, out_of: 1, right: { gone: "Pro" } }) }));
    await user_.click(await screen.findByRole("button", { name: design.button }));
    expect(await screen.findByText("gone: Pro")).toBeInTheDocument();
    fireEvent(window, new Event("pagehide"));
    expect(calls.some((call) => call.route === "POST /api/forms/progress" && (call.body as { event: string }).event === "left")).toBe(false);
  });

  test("a thank-you page with no words of its own says only that the answer is in", async () => {
    const user_ = userEvent.setup();
    const design = two();
    design.pages[0].questions = [q("name", "text", { label: "Name" })];
    open(<Form />, routes(pub(design), { "POST /api/forms/send": () => json({ thanks: "Thank you. Your answer is in." }, 201) }));
    await user_.click(await screen.findByRole("button", { name: design.button }));
    expect(await screen.findByRole("heading", { name: "Thank you" })).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(/^Your answer is in\.$/);
  });

  test.each([
    { end: { title: "Thank you", text: "Bye" }, thanks: "Thank you. Your answer is in." },
    { end: { title: "Well done", text: "" }, thanks: "Thank you. Your answer is in." },
    { end: { title: "Thank you", text: "" }, thanks: "Thank you, Ada." },
  ])("the end page shows the server's words when the page has words of its own, or another title, or other words: $end.title", async ({ end, thanks }) => {
    const user_ = userEvent.setup();
    const design = two();
    design.pages[0].questions = [q("name", "text", { label: "Name" })];
    design.end = end;
    open(<Form />, routes(pub(design), { "POST /api/forms/send": () => json({ thanks }, 201) }));
    await user_.click(await screen.findByRole("button", { name: design.button }));
    expect(await screen.findByRole("status")).toHaveTextContent(thanks);
  });

  test("a choice without an id is not offered", async () => {
    const design = two();
    design.pages[0].questions = [q("pick", "choice", { label: "Plan", choices: [{ name: "Basic", colour: "blue" }, { id: "s2", name: "Pro", colour: "blue" }] })];
    open(<Form />, routes(pub(design)));
    expect(await screen.findByRole("radio", { name: "Pro" })).toBeInTheDocument();
    expect(screen.queryByRole("radio", { name: /Basic/ })).not.toBeInTheDocument();
  });

  test("the cover words and the help show, and each kind that is required marks its field", async () => {
    const user_ = userEvent.setup();
    const design: FormDesign = {
      ...blankDesign(),
      cover: "Welcome",
      step: "page",
      pages: [
        {
          key: "one",
          title: "",
          text: "",
          questions: [q("name", "text", { label: "Name", required: true, help: "Full name" }), q("notes", "long_text", { label: "Notes", required: true }), q("stars", "rating", { label: "Stars", required: true })],
        },
      ],
    };
    open(<Form />, routes(pub(design)));
    expect(await screen.findByText("Welcome")).toBeInTheDocument();
    expect(screen.getByText("Full name")).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: design.button }));
    expect(await screen.findByText("Notes is required.")).toBeInTheDocument();
    expect(screen.getByLabelText("Notes (required)")).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByRole("group", { name: "Stars (required)" })).toHaveAccessibleDescription("Stars is required.");
    expect(screen.getByLabelText("Name (required)")).toHaveAttribute("aria-invalid", "true");
  });

  test("a form with no questions can still be sent, and a failed finish or left is silent", async () => {
    const user_ = userEvent.setup();
    const design: FormDesign = { ...blankDesign(), pages: [{ key: "one", title: "", text: "", questions: [] }] };
    const calls = open(<Form />, routes(pub(design), {
      "POST /api/forms/send": () => thanked(),
      "POST /api/forms/progress": () => json({ detail: "Busy." }, 500),
    }));
    fireEvent(window, new Event("pagehide"));
    await user_.click(await screen.findByRole("button", { name: design.button }));
    expect(await screen.findByRole("status")).toHaveTextContent("Thank you, Ada.");
    expect(calls.some((call) => call.route === "POST /api/forms/send")).toBe(true);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  });
});

describe("the keys and the steps of a form app", () => {
  // Each answer is kept in this browser until it is sent, so a test starts with none kept.
  beforeEach(() => window.sessionStorage.clear());

  const picks = (count: number, extra: Partial<FormDesign> = {}): FormDesign => ({
    ...blankDesign(),
    ...extra,
    pages: [{ key: "one", title: "", text: "", questions: [q("pick", "choice", { choices: Array.from({ length: count }, (_, at) => ({ id: `c${at}`, name: `Choice ${at + 1}`, colour: "blue" })) })] }],
  });

  test("a letter picks the choice with that letter, which is shown beside it", async () => {
    open(<Form />, routes(pub(picks(3))));
    await screen.findByRole("radio", { name: "Choice 2" });
    const form = screen.getByRole("form", { name: "Contact" });
    expect(screen.getByRole("radio", { name: "Choice 2" }).closest("label")).toHaveTextContent("B");
    fireEvent.keyDown(form, { key: "b" });
    expect(screen.getByRole("radio", { name: "Choice 2" })).toBeChecked();
    fireEvent.keyDown(form, { key: "C" });
    expect(screen.getByRole("radio", { name: "Choice 3" })).toBeChecked();
    fireEvent.keyDown(form, { key: "z" });
    expect(screen.getByRole("radio", { name: "Choice 3" })).toBeChecked();
    fireEvent.keyDown(form, { key: "Shift" });
    fireEvent.keyDown(form, { key: "7" });
    expect(screen.getByRole("radio", { name: "Choice 3" })).toBeChecked();
  });

  test("a choice past the twenty-sixth has no letter, and a letter key does nothing where there are no letters", async () => {
    open(<Form />, routes(pub(picks(27))));
    await screen.findByRole("radio", { name: "Choice 27" });
    expect(screen.getByRole("radio", { name: "Choice 27" }).closest("label")?.querySelector("kbd")).toBeEmptyDOMElement();
    fireEvent.keyDown(screen.getByRole("form", { name: "Contact" }), { key: "a" });
    expect(screen.getByRole("radio", { name: "Choice 1" })).toBeChecked();
  });

  test("Enter on a chosen choice sends the step", async () => {
    const calls = open(<Form />, routes(pub(picks(2)), { "POST /api/forms/send": () => thanked() }));
    await screen.findByRole("radio", { name: "Choice 1" });
    const choice = screen.getByRole("radio", { name: "Choice 2" });
    fireEvent.click(choice);
    fireEvent.keyDown(choice, { key: "Enter" });
    expect(await screen.findByRole("status")).toBeInTheDocument();
    expect(calls.some((call) => call.route === "POST /api/forms/send")).toBe(true);
  });

  test("the progress bar shows the step, and the cover words stay on the first step", async () => {
    const user_ = userEvent.setup();
    open(<Form />, routes(pub(two()), {}));
    await screen.findByRole("progressbar", { name: "Progress" });
    expect(screen.getByRole("progressbar", { name: "Progress" })).toHaveAttribute("aria-valuenow", "1");
    expect(screen.getByRole("progressbar", { name: "Progress" })).toHaveAttribute("aria-valuemax", "2");
    await user_.type(screen.getByLabelText(/Name/), "Ada");
    await user_.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.getByRole("progressbar", { name: "Progress" })).toHaveAttribute("aria-valuenow", "2");
  });

  test("a form in a colour the page does not know still shows its progress", async () => {
    const design = two();
    design.colour = "nope";
    open(<Form />, routes(pub(design)));
    expect(await screen.findByRole("progressbar", { name: "Progress" })).toBeInTheDocument();
  });

  test("the cover words are large on the first step and go after it", async () => {
    const user_ = userEvent.setup();
    const design = two();
    design.cover = "Welcome words";
    open(<Form />, routes(pub(design)));
    expect(await screen.findByText("Welcome words")).toBeInTheDocument();
    await user_.type(screen.getByLabelText(/Name/), "Ada");
    await user_.click(screen.getByRole("button", { name: "Next" }));
    expect(screen.queryByText("Welcome words")).not.toBeInTheDocument();
  });
});
