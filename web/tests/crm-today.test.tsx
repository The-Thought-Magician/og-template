import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test } from "vitest";
import CrmPage from "@/app/crm/[id]/page";
import { url } from "./navigation";
import { Boundary, config, json, notFoundDigest, open } from "./server";

const on = () => json({ ...config, tables: true, crm: true });
const crm = { id: "c1", book_id: "b1", team_id: "t1", title: "Sales", currency: "USD", role: "owner", roles: {}, chances: {}, stale_days: 14 };
const task = (id: string, text: string, extra: Record<string, unknown> = {}) => ({ id, text, day: "2027-01-01", done: false, row: null, person: { id: "u1", name: "Ada" }, ...extra });
const today = { late: [task("t1", "Call Ada")], today: [task("t2", "Send the offer", { row: { id: "r1", name: "Ada Lovelace" } })], next: [] };
const routes = (extra: Record<string, unknown> = {}) => ({
  "GET /api/config": on,
  "GET /api/crm/c1": () => json(crm),
  "GET /api/crm/c1/tasks?everyone=false": () => json(today),
  ...extra,
});

beforeEach(() => {
  url.id = "c1";
});

describe("the page", () => {
  test("it is not there while the CRM is off", async () => {
    open(
      <Boundary>
        <CrmPage />
      </Boundary>,
      { "GET /api/config": () => json(config) },
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("a CRM that is not there is not found", async () => {
    url.id = "c9";
    open(
      <Boundary>
        <CrmPage />
      </Boundary>,
      { "GET /api/config": on, "GET /api/crm/c9": () => json({ detail: "That CRM does not exist." }, 404) },
    );
    expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
  });

  test("a failure to read the CRM is said", async () => {
    open(<CrmPage />, { "GET /api/config": on, "GET /api/crm/c1": () => json({ detail: "Something went wrong. Try again." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong.");
  });

  test("the sections are tabs, and Today is the one on show", async () => {
    open(<CrmPage />, routes());
    expect(await screen.findByRole("heading", { name: "Sales" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Today" })).toHaveAttribute("aria-current", "page");
  });

  test("the book is linked from Settings", async () => {
    url.search = "?show=settings";
    open(<CrmPage />, routes());
    expect(await screen.findByRole("link", { name: "Open the book in Tables" })).toHaveAttribute("href", "/tables/b1");
  });
});

describe("today", () => {
  test("late, today and the next days are listed, with the row each task is about", async () => {
    open(<CrmPage />, routes());
    expect(await screen.findByRole("heading", { name: "Late" })).toBeInTheDocument();
    expect(screen.getByText("Call Ada")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Ada Lovelace" })).toHaveAttribute("href", "/crm/c1/r1");
    expect(screen.getByText("Nothing in the next 7 days.")).toBeInTheDocument();
  });

  test("a task is said to be the person's own, someone else's, or everybody's", async () => {
    open(
      <CrmPage />,
      routes({
        "GET /api/crm/c1/tasks?everyone=false": () =>
          json({ late: [task("t1", "Mine task"), task("t2", "Bob task", { person: { id: "u2", name: "Bob" } }), task("t3", "Shared task", { person: null })], today: [], next: [] }),
      }),
    );
    expect(await screen.findByText(/· Mine$/, { selector: "p" })).toBeInTheDocument();
    expect(screen.getByText(/· For Bob$/, { selector: "p" })).toBeInTheDocument();
    expect(screen.getByText(/· Everybody's$/, { selector: "p" })).toBeInTheDocument();
  });

  test("Everybody's asks for every task of the CRM", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "GET /api/crm/c1/tasks?everyone=true": () => json({ late: [], today: [], next: [] }) }));
    await user.click(await screen.findByRole("button", { name: "Everybody's" }));
    await waitFor(() => expect(calls.at(-1)?.route).toBe("GET /api/crm/c1/tasks?everyone=true"));
    expect(screen.getByRole("button", { name: "Everybody's" })).toHaveAttribute("aria-pressed", "true");
    await user.click(screen.getByRole("button", { name: "Mine" }));
    await waitFor(() => expect(calls.at(-1)?.route).toBe("GET /api/crm/c1/tasks?everyone=false"));
  });

  test("a failed read of the tasks is said", async () => {
    open(<CrmPage />, routes({ "GET /api/crm/c1/tasks?everyone=false": () => json({ detail: "Team not found." }, 404) }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Team not found.");
  });

  test("a task is ticked off and the list is read again", async () => {
    const user = userEvent.setup();
    const calls = open(
      <CrmPage />,
      routes({
        "POST /api/crm-tasks/t1": () => new Response(null, { status: 204 }),
      }),
    );
    await user.click(await screen.findByRole("checkbox", { name: "Done: Call Ada" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Ticked off the task.");
    expect(calls.find((call) => call.route === "POST /api/crm-tasks/t1")?.body).toEqual({ done: true });
  });

  test("a task is changed: its words and its day", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "POST /api/crm-tasks/t1": () => new Response(null, { status: 204 }) }));
    await user.click(await screen.findByRole("button", { name: "Change Call Ada" }));
    const form = screen.getByRole("form", { name: "Change the task Call Ada" });
    const words = within(form).getByRole("textbox", { name: "What to do" });
    await user.clear(words);
    await user.type(words, "Call Ada back");
    fireEvent.change(within(form).getByLabelText("Day"), { target: { value: "2027-01-03" } });
    await user.click(within(form).getByRole("button", { name: "Save the task" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved the task.");
    expect(calls.find((call) => call.route === "POST /api/crm-tasks/t1")?.body).toEqual({ text: "Call Ada back", day: "2027-01-03" });
    await waitFor(() => expect(screen.getByRole("button", { name: "Change Call Ada" })).toHaveFocus());
  });

  test("a tick that fails leaves the box empty and says why", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/crm-tasks/t1": () => json({ detail: "Not yours to tick." }, 403) }));
    await user.click(await screen.findByRole("checkbox", { name: "Done: Call Ada" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not yours to tick.");
    expect(screen.getByRole("checkbox", { name: "Done: Call Ada" })).not.toBeChecked();
  });

  test("a ticked task leaves the list, and focus goes to the heading", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/crm-tasks/t1": () => new Response(null, { status: 204 }) }));
    await user.click(await screen.findByRole("checkbox", { name: "Done: Call Ada" }));
    await waitFor(() => expect(screen.getByRole("heading", { name: "Tasks" })).toHaveFocus());
  });

  test("Keep it as it was in a change gives the focus back to its Change button", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes());
    await user.click(await screen.findByRole("button", { name: "Change Call Ada" }));
    await user.click(screen.getByRole("button", { name: "Keep it as it was" }));
    await waitFor(() => expect(screen.getByRole("button", { name: "Change Call Ada" })).toHaveFocus());
  });

  test("a change that fails keeps the words, and Keep it as it was closes the form", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/crm-tasks/t1": () => json({ detail: "Changed meanwhile." }, 409) }));
    await user.click(await screen.findByRole("button", { name: "Change Call Ada" }));
    const form = screen.getByRole("form", { name: "Change the task Call Ada" });
    await user.type(within(form).getByRole("textbox", { name: "What to do" }), " now");
    await user.click(within(form).getByRole("button", { name: "Save the task" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Changed meanwhile.");
    expect(within(form).getByRole("textbox", { name: "What to do" })).toHaveValue("Call Ada now");
    await user.click(within(form).getByRole("button", { name: "Keep it as it was" }));
    expect(screen.queryByRole("form", { name: "Change the task Call Ada" })).toBeNull();
  });

  test("a task is removed after a question, and focus goes to the heading", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "DELETE /api/crm-tasks/t1": () => new Response(null, { status: 204 }) }));
    await user.click(await screen.findByRole("button", { name: "Change Call Ada" }));
    await user.click(screen.getByRole("button", { name: "Remove Call Ada" }));
    await user.click(screen.getByRole("button", { name: "Remove the task" }));
    await waitFor(() => expect(calls.some((call) => call.route === "DELETE /api/crm-tasks/t1")).toBe(true));
    await waitFor(() => expect(screen.getByRole("heading", { name: "Tasks" })).toHaveFocus());
  });

  test("a removal that fails says why and moves no focus", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "DELETE /api/crm-tasks/t1": () => json({ detail: "Not yours to remove." }, 403) }));
    await user.click(await screen.findByRole("button", { name: "Change Call Ada" }));
    await user.click(screen.getByRole("button", { name: "Remove Call Ada" }));
    await user.click(screen.getByRole("button", { name: "Remove the task" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Not yours to remove.");
    expect(screen.getByRole("heading", { name: "Tasks" })).not.toHaveFocus();
  });

  test("a task is added, for the person by default, or for everybody", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "POST /api/crm/c1/tasks": () => json(task("t9", "Ring Bo"), 201) }));
    await user.click(await screen.findByRole("button", { name: "New task" }));
    const form = screen.getByRole("form", { name: "Add a task" });
    await user.type(within(form).getByRole("textbox", { name: "What to do" }), "Ring Bo");
    await user.click(within(form).getByRole("checkbox", { name: "Everybody's task, not mine" }));
    await user.click(within(form).getByRole("button", { name: "Add the task" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Added the task.");
    const body = calls.find((call) => call.route === "POST /api/crm/c1/tasks")?.body as { text: string; person: unknown; row: unknown };
    expect(body.text).toBe("Ring Bo");
    expect(body.person).toBeNull();
    expect(body.row).toBeUndefined();
  });

  test("a task that is not added keeps its words", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes({ "POST /api/crm/c1/tasks": () => json({ detail: "Pick someone in the team." }, 422) }));
    await user.click(await screen.findByRole("button", { name: "New task" }));
    const form = screen.getByRole("form", { name: "Add a task" });
    await user.type(within(form).getByRole("textbox", { name: "What to do" }), "Ring Bo");
    await user.click(within(form).getByRole("button", { name: "Add the task" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Pick someone in the team.");
    expect(within(form).getByRole("textbox", { name: "What to do" })).toHaveValue("Ring Bo");
  });

  test("a viewer sees the tasks and no control to change them", async () => {
    open(<CrmPage />, routes({ "GET /api/crm/c1": () => json({ ...crm, role: "viewer" }) }));
    expect(await screen.findByText("Call Ada")).toBeInTheDocument();
    expect(screen.queryByRole("checkbox", { name: "Done: Call Ada" })).toBeNull();
    expect(screen.queryByRole("form", { name: "Add a task" })).toBeNull();
    expect(screen.queryByRole("button", { name: "New task" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Change Call Ada" })).toBeNull();
  });
});

describe("the panels of the tasks", () => {
  test("New task closes with Close, and nothing is sent", async () => {
    const user = userEvent.setup();
    const calls = open(<CrmPage />, routes({ "POST /api/crm/c1/tasks": () => json(task("t9", "Ring Bo"), 201) }));
    await user.click(await screen.findByRole("button", { name: "New task" }));
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("form", { name: "Add a task" })).toBeNull();
    expect(calls.some((call) => call.route === "POST /api/crm/c1/tasks")).toBe(false);
  });

  test("a task's panel closes with Close, and focus goes back to its words", async () => {
    const user = userEvent.setup();
    open(<CrmPage />, routes());
    await user.click(await screen.findByRole("button", { name: "Change Call Ada" }));
    await user.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog", { name: "Change the task" })).toBeNull();
    await waitFor(() => expect(screen.getByRole("button", { name: "Change Call Ada" })).toHaveFocus());
  });
});
