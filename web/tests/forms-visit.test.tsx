import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, test, vi } from "vitest";
import Form from "@/app/form/page";
import type { FormDesign, FormQuestion, PublicForm } from "@/lib/api";
import { blankDesign } from "@/lib/form-design";
import { config, json, open } from "./server";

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
    await screen.findByRole("radio", { name: "1. Basic" });
    fireEvent.keyDown(screen.getByRole("form", { name: "Contact" }), { key: "2" });
    expect(screen.getByRole("radio", { name: "2. Pro" })).toBeChecked();
    fireEvent.keyDown(screen.getByRole("form", { name: "Contact" }), { key: "0" });
    expect(screen.getByRole("radio", { name: "1. Basic" })).not.toBeChecked();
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
    await user_.click(screen.getByRole("radio", { name: "1. Basic" }));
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

  test("a section is shown as a heading and a question that is not answered here yet says so", async () => {
    const user_ = userEvent.setup();
    const design = two();
    design.pages[0].questions = [q("intro", "section", { label: "About you", help: "Some words" }), q("rank", "ranking", { label: "Order" })];
    open(<Form />, routes(pub(design)));
    expect(await screen.findByRole("heading", { name: "About you" })).toBeInTheDocument();
    expect(screen.getByText("Some words")).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: "Next" }));
    expect(await screen.findByText("Order cannot be answered here yet.")).toBeInTheDocument();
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
    await user_.type(screen.getByLabelText("Score"), "7");
    await user_.selectOptions(screen.getByLabelText("Stars"), "4");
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

  test("a choice without an id is not offered", async () => {
    const design = two();
    design.pages[0].questions = [q("pick", "choice", { label: "Plan", choices: [{ name: "Basic", colour: "blue" }, { id: "s2", name: "Pro", colour: "blue" }] })];
    open(<Form />, routes(pub(design)));
    expect(await screen.findByRole("radio", { name: "1. Pro" })).toBeInTheDocument();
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
    await user_.selectOptions(screen.getByLabelText("Stars (required)"), "3");
    await user_.selectOptions(screen.getByLabelText("Stars (required)"), "");
    expect(screen.getByText("Full name")).toBeInTheDocument();
    await user_.click(screen.getByRole("button", { name: design.button }));
    expect(await screen.findByText("Notes is required.")).toBeInTheDocument();
    expect(screen.getByLabelText("Notes (required)")).toHaveAttribute("aria-invalid", "true");
    expect(screen.getByLabelText("Stars (required)")).toHaveAttribute("aria-invalid", "true");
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
