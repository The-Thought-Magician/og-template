import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test } from "vitest";
import Assistant from "@/app/assistant/page";
import { Header } from "@/components/header";
import { SessionProvider } from "@/components/session";
import { router, url } from "./navigation";
import { Boundary, config, json, notFoundDigest, open, serve, signedOut, stream, user } from "./server";

const owner = () => json({ ...user, assistant: true });
const at = "2030-01-01T10:00:00Z";
const empty = {
  stopped: false,
  voice_seconds: null,
  telegram: { configured: false, linked: false },
  budget: { spent_usd: "0", limit_usd: "1", timezone: "Asia/Kolkata" },
  messages: [],
  approvals: [],
  activity: [],
  reminders: [],
  events: [],
  notes: [],
  notices: [],
};
const full = {
  ...empty,
  telegram: { configured: true, linked: true },
  budget: { spent_usd: "0.01234", limit_usd: "1", timezone: "Asia/Kolkata" },
  messages: [
    { id: "m1", role: "user", text: "Hi" },
    { id: "m2", role: "assistant", text: "[click](http://evil.example) <img src=x>" },
  ],
  approvals: [{ id: "a1", preview: "Send an email\nTo: bob@example.com", expires_at: at }],
  activity: [
    { id: "x1", tool: "create_event", status: "done", preview: "Tea", result: "Created.", created_at: at, can_undo: true },
    { id: "x2", tool: "current_time", status: "done", preview: "", result: "", created_at: at, can_undo: false },
  ],
  reminders: [
    { id: "r1", text: "Stretch", ask_ai: false, due_at: at, repeat: "once" },
    { id: "r2", text: "Summary", ask_ai: true, due_at: at, repeat: "daily" },
  ],
  events: [
    { id: "e1", title: "Dentist", starts_at: at, ends_at: at, details: "Room 2" },
    { id: "e2", title: "Walk", starts_at: at, ends_at: null, details: "" },
  ],
  notes: [{ id: "n1", kind: "memory", content: "Likes tea", from_others: true }],
  notices: [
    { id: "t1", text: "Reminder: Water", created_at: at, delivery: "unconfirmed" },
    { id: "t2", text: "Reminder: Food", created_at: at, delivery: "sent" },
  ],
};

// Each section is on show when the address says so, as in the page's tabs.
const tab = (name: string) => {
  url.search = `show=${name}`;
};

const get = "GET /api/assistant";
const said = (name: string, data: object) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;

function show(routes: Parameters<typeof open>[1] = {}, data: object = full) {
  return open(<Assistant />, { "GET /api/auth/me": owner, [get]: () => json(data), "GET /api/assistant/google": () => json({ ready: false, grants: [] }), ...routes });
}

afterEach(() => {
  url.search = "";
});

const press = async (name: string | RegExp) => userEvent.click(await screen.findByRole("button", { name }));
const posted = (calls: ReturnType<typeof serve>) => calls.filter((call) => call.route.startsWith("POST")).map((call) => [call.route.slice("POST /api/assistant/".length), call.body]);

test("shows the chat, what is waiting, and what is spent", async () => {
  show();
  expect(await screen.findByText(/AI spending today: \$0.01234 of \$1/)).toBeInTheDocument();
  expect(document.title).toBe("Assistant · Acme");
  const log = within(screen.getByRole("log"));
  expect(log.getAllByRole("listitem").map((item) => item.textContent)).toEqual(["You: Hi", "Assistant: [click](http://evil.example) <img src=x>"]);
  expect(log.queryByRole("link")).not.toBeInTheDocument();
  expect(log.queryByRole("img")).not.toBeInTheDocument();
  expect(screen.getByText(/To: bob@example.com/).textContent).toBe("Send an email\nTo: bob@example.com");
  expect(screen.getByRole("button", { name: "Approve" })).toHaveAccessibleDescription(/bob@example.com/);
});

test("shows the reminders and the calendar on the schedule", async () => {
  tab("schedule");
  show();
  expect(await screen.findByText(/repeats daily, the assistant runs this/)).toBeInTheDocument();
  expect(screen.getByText("Room 2")).toBeInTheDocument();
  // A waiting approval is kept in view on every section, not only in the chat.
  expect(screen.getByRole("button", { name: "Approve" })).toBeInTheDocument();
});

test("shows the memory, and an entry opens to be read", async () => {
  tab("memory");
  show();
  await press(/Likes tea/);
  expect(await screen.findByText(/written after reading text from others/)).toBeInTheDocument();
});

test("shows the activity, with the messages sent and the tools used", async () => {
  tab("activity");
  show();
  expect(await screen.findByText(/May not have arrived on Telegram/)).toBeInTheDocument();
  expect(screen.getAllByText("Details")).toHaveLength(1);
});

test("shows the Telegram link", async () => {
  tab("telegram");
  show();
  expect(await screen.findByText("An account is linked.")).toBeInTheDocument();
});

test("does not say Waiting for you when nothing waits, and the chat is there", async () => {
  show({}, empty);
  expect(await screen.findByRole("button", { name: "New chat" })).toBeInTheDocument();
  expect(screen.queryByText("Waiting for you")).not.toBeInTheDocument();
});

test.each([
  ["schedule", ["No reminders. Ask for one in the chat.", "No events."]],
  ["memory", ["Nothing is saved yet."]],
  ["activity", ["None yet.", "The assistant has not used a tool yet."]],
  ["telegram", ["No account is linked.", "The bot token is not set. See docs/assistant.md."]],
])("says when there is nothing yet on %s", async (section, texts) => {
  tab(section);
  show({}, empty);
  for (const text of texts) {
    expect(await screen.findByText(text)).toBeInTheDocument();
  }
});

test("offers no unlink when no account is linked", async () => {
  tab("telegram");
  show({}, empty);
  expect(await screen.findByText("No account is linked.")).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Unlink" })).not.toBeInTheDocument();
});

test("is not there for anyone else", async () => {
  open(
    <Boundary>
      <Assistant />
      <Header />
    </Boundary>,
  );
  expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
});

test("is in the navigation for the owner only", async () => {
  open(<Header />, { "GET /api/auth/me": owner });
  expect(await screen.findByRole("link", { name: "Assistant" })).toHaveAttribute("href", "/assistant");
});

test("sends a signed out visitor to the login page", async () => {
  open(<Assistant />, { "GET /api/auth/me": signedOut });
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
});

test("shows why it could not load", async () => {
  show({ [get]: () => json({ detail: "The database is down." }, 500) });
  expect(await screen.findByRole("alert")).toHaveTextContent("The database is down.");
});

test("loads again when the window gets the focus", async () => {
  show({ [get]: [() => json(empty), () => json(full)] });
  await screen.findByRole("button", { name: "New chat" });
  act(() => void window.dispatchEvent(new Event("focus")));
  expect(await screen.findByRole("button", { name: "Approve" })).toBeInTheDocument();
});

test("posts what the owner presses in the chat", async () => {
  const ok = () => new Response(null, { status: 204 });
  const decided = () => json({ status: "done" });
  const calls = show({ "POST /api/assistant/approvals/a1/approve": decided, "POST /api/assistant/approvals/a1/refuse": decided, "POST /api/assistant/stop": ok });
  await press("Approve");
  await press("Refuse");
  await press("Stop everything");
  await waitFor(() => expect(posted(calls)).toHaveLength(3));
  expect(posted(calls)).toEqual([
    ["approvals/a1/approve", undefined],
    ["approvals/a1/refuse", undefined],
    ["stop", { stopped: true }],
  ]);
});

test("posts an undo from the activity", async () => {
  tab("activity");
  const calls = show({ "POST /api/assistant/actions/x1/undo": () => new Response(null, { status: 204 }) });
  await press(/^Undo/);
  await waitFor(() => expect(posted(calls)).toHaveLength(1));
  expect(posted(calls)).toEqual([["actions/x1/undo", undefined]]);
});

test("posts a reminder or an event that is deleted after a second press", async () => {
  tab("schedule");
  const ok = () => new Response(null, { status: 204 });
  const calls = show({ "POST /api/assistant/reminders/r1/delete": ok, "POST /api/assistant/events/e1/delete": ok });
  for (const what of ["Stretch", "Dentist"]) {
    await press(`Delete: ${what}`);
    await press(`Confirm delete: ${what}`);
  }
  await waitFor(() => expect(posted(calls)).toHaveLength(2));
  expect(posted(calls)).toEqual([
    ["reminders/r1/delete", undefined],
    ["events/e1/delete", undefined],
  ]);
});

test("saves and deletes a memory entry after a second press", async () => {
  tab("memory");
  const ok = () => new Response(null, { status: 204 });
  const calls = show({ "POST /api/assistant/notes/n1": ok, "POST /api/assistant/notes/n1/delete": ok });
  await press(/Likes tea/);
  await userEvent.type(screen.getByDisplayValue("Likes tea"), " a lot");
  await press(/^Save/);
  await press("Delete: Likes tea");
  await press("Confirm delete: Likes tea");
  await waitFor(() => expect(posted(calls)).toHaveLength(2));
  expect(posted(calls)).toEqual([
    ["notes/n1", { content: "Likes tea a lot" }],
    ["notes/n1/delete", undefined],
  ]);
});

test("a delete needs a second press that is not undone by leaving", async () => {
  tab("schedule");
  const calls = show();
  await press("Delete: Walk");
  await userEvent.tab();
  expect(screen.getByRole("button", { name: "Delete: Walk" })).toBeInTheDocument();
  expect(posted(calls)).toEqual([]);
});

test("shows why an action failed", async () => {
  show({ "POST /api/assistant/approvals/a1/approve": () => json({ detail: "This is no longer waiting for you." }, 409) });
  await press("Approve");
  expect(await screen.findByRole("alert")).toHaveTextContent("This is no longer waiting for you.");
});

test("turns a stopped assistant on again", async () => {
  const calls = show({ "POST /api/assistant/stop": () => new Response(null, { status: 204 }) }, { ...full, stopped: true });
  expect(await screen.findByText(/No tool, reminder or scheduled prompt runs/)).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  await press("Turn on again");
  expect(posted(calls)).toEqual([["stop", { stopped: false }]]);
});

test("adds a note in its own panel, and keeps the text when that fails", async () => {
  tab("memory");
  const add = "POST /api/assistant/notes";
  const calls = show({ [add]: [() => json({ detail: "Too long." }, 422), () => new Response(null, { status: 201 })] }, empty);
  await press("New entry");
  const box = await screen.findByRole("textbox", { name: "New entry" });
  await userEvent.selectOptions(screen.getByLabelText("Kind"), "draft");
  await userEvent.type(box, "Dear Bob");
  await press("Add");
  expect(await screen.findByRole("alert")).toHaveTextContent("Too long.");
  expect(box).toHaveValue("Dear Bob");
  await press("Add");
  await waitFor(() => expect(screen.queryByRole("textbox", { name: "New entry" })).not.toBeInTheDocument());
  expect(posted(calls)[0]).toEqual(["notes", { kind: "draft", content: "Dear Bob" }]);
});

test("gives a link code, or says why not", async () => {
  tab("telegram");
  const route = "POST /api/assistant/telegram/code";
  show({ [route]: [() => json({ detail: "Try later." }, 500), () => json({ code: "abc123" })] });
  await press("Get a link code");
  expect(await screen.findByRole("alert")).toHaveTextContent("Try later.");
  await press("Get a link code");
  expect(await screen.findByText("/start abc123")).toBeInTheDocument();
});

const send = "POST /api/assistant/messages";
const say = async (words: string) => userEvent.type(await screen.findByLabelText("Your message"), `${words}{Enter}`);

test("streams an answer and then loads what was kept", async () => {
  let out!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({ start: (controller) => void (out = controller) });
  const push = (chunk: string) => act(async () => out.enqueue(new TextEncoder().encode(chunk)));
  const after = { ...empty, messages: [{ id: "m9", role: "assistant", text: "Hello, kept" }] };
  const calls = show({ [send]: () => new Response(body), [get]: [() => json(empty), () => json(after)] });
  await say("  ");
  await say("Hi{Enter}");
  expect(screen.getByRole("log")).toHaveTextContent("You: HiAssistant: Writing");
  await push(said("text", { text: "Hel" }));
  expect(screen.getByRole("log")).toHaveTextContent("Assistant: Hel");
  await push(said("done", {}));
  expect(await screen.findByText("Hello, kept")).toBeInTheDocument();
  expect(screen.getByRole("log")).not.toHaveTextContent("You: Hi");
  expect(posted(calls)).toEqual([["messages", { content: "Hi" }]]);
});

test("gives the message back when the answer fails", async () => {
  show({ [send]: () => stream(said("error", { detail: "Today's AI limit is used up." })) });
  await say("Hi");
  expect(await screen.findByRole("alert")).toHaveTextContent("Today's AI limit is used up.");
  expect(screen.getByLabelText("Your message")).toHaveValue("Hi");
});

test("stops reading when the page is left", async () => {
  let drop!: (error: Error) => void;
  const answer = () => new Promise<Response>((_, reject) => void (drop = reject));
  const calls = serve({ "GET /api/config": () => json(config), "GET /api/auth/me": owner, [get]: () => json(empty), [send]: answer });
  const view = render(
    <SessionProvider>
      <Assistant />
    </SessionProvider>,
  );
  await say("Hi");
  view.unmount();
  await act(async () => drop(new Error("aborted")));
  expect(calls.at(-1)!.route).toBe(send);
  expect(calls.at(-1)!.signal!.aborted).toBe(true);
});

test("starts a new chat, or says why not", async () => {
  const route = "POST /api/assistant/new";
  const calls = show({ [route]: [() => json({ detail: "Busy." }, 500), () => new Response(null, { status: 204 })] });
  await press("New chat");
  expect(await screen.findByRole("alert")).toHaveTextContent("Busy.");
  await press("New chat");
  await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  expect(posted(calls)).toHaveLength(2);
});

test.each([
  ["approve", "done", "Done."],
  ["refuse", "refused", "Refused. Nothing was done."],
  ["approve", "failed", "It did not work. See Activity for why."],
  ["approve", "unknown", "It is not known whether this happened. Check before trying again."],
])("says how a press of %s ended: %s", async (answer, status, message) => {
  show({ [`POST /api/assistant/approvals/a1/${answer}`]: () => json({ status }) });
  await press(answer === "approve" ? "Approve" : "Refuse");
  expect(await screen.findByText(message)).toHaveAttribute("role", "status");
});

test("shows the Google connections on the page", async () => {
  url.search = "google=mail-connected";
  show({ "GET /api/assistant/google": () => json({ ready: false, grants: [] }) });
  expect(await screen.findByRole("heading", { name: "Google" })).toBeInTheDocument();
  expect(await screen.findByText(/Google is not set up on this server/)).toBeInTheDocument();
});

test("shows the browser on its own tab", async () => {
  tab("browser");
  show({ "GET /api/assistant/browser": () => json({ on: false, running: false, sites: [] }) });
  expect(await screen.findByRole("heading", { name: "Browser" })).toBeInTheDocument();
  expect(await screen.findByText(/The browser is off/)).toBeInTheDocument();
});

test("keeps every line of a long approval, and breaks a long word instead of cutting it", async () => {
  const preview = ["Send this email", `To: ${"x".repeat(200)}@example.com`, "", "Line one.", `https://example.com/${"a".repeat(300)}`].join("\n");
  show({}, { ...full, approvals: [{ id: "a2", preview, expires_at: at }] });
  const text = await screen.findByText(/Send this email/);
  expect(text.textContent).toBe(preview);
  expect(text).toHaveClass("wrap-break-word");
});

test("closes a memory entry and a new entry with their Close buttons", async () => {
  tab("memory");
  show();
  await press(/Likes tea/);
  expect(await screen.findByText(/written after reading text from others/)).toBeInTheDocument();
  await press("Close");
  await waitFor(() => expect(screen.queryByText(/written after reading text from others/)).not.toBeInTheDocument());
  await press("New entry");
  await press("Close");
  await waitFor(() => expect(screen.queryByRole("textbox", { name: "New entry" })).not.toBeInTheDocument());
});

test("unlinks the Telegram account", async () => {
  tab("telegram");
  const calls = show({ "POST /api/assistant/telegram/unlink": () => new Response(null, { status: 204 }) });
  await press("Unlink");
  await waitFor(() => expect(posted(calls)).toHaveLength(1));
  expect(posted(calls)).toEqual([["telegram/unlink", undefined]]);
});

