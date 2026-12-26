import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import Detail from "@/app/insights/[id]/page";
import { Finding } from "@/components/report";
import { router, url } from "./navigation";
import { Boundary, config, json, notFoundDigest, open, signedOut, stream } from "./server";

const message = (id: string, role: string, content: string) => ({ id, role, content, created_at: "2026-05-01T10:00:00Z" });
const insight = {
  id: "i1",
  source: "books",
  title: "Dune report",
  created_at: "2026-05-01T10:00:00Z",
  snapshot: {
    title: "Dune",
    source_name: "Open Library",
    source_url: "https://books.example.com/dune",
    fetched_at: "2026-05-01T09:59:00Z",
    facts: [
      { key: "pages", label: "Pages", value: 412, unit: "pages" },
      { key: "awards", label: "Awards", value: 0, unit: null },
    ],
    highlights: [{ label: "Longest part", value: "Parts one and two, 200 pages each", evidence: ["pages"] }],
  },
  report: {
    summary: "A long book.\nStill popular.",
    findings: [{ title: "Length", detail: "It is long.", evidence: ["pages", "awards", "gone"] }],
  },
  suggestions: ["Who wrote it?"],
  notice: "Book data may be old.",
  messages: [message("m1", "user", "Is it good?"), message("m2", "assistant", "<b>Yes</b>")],
};

const chat = "POST /api/insights/i1/messages";
const event = (name: string, data: object) => `event: ${name}\ndata: ${JSON.stringify(data)}\n\n`;
const answered = (question: string, answer: string) => () =>
  stream(
    event("text", { text: answer }),
    event("done", { messages: [message("m3", "user", question), message("m4", "assistant", answer)] }),
  );

function show(routes = {}, changes: object = {}) {
  return open(<Detail />, { "GET /api/insights/i1": () => json({ ...insight, ...changes }), ...routes });
}

const input = () => screen.findByLabelText("Your question");
const said = () => within(screen.getByRole("log")).queryAllByRole("listitem").map((item) => item.textContent);
const ask = async (question: string) => userEvent.type(await input(), `${question}{Enter}`);

function held() {
  let out!: ReadableStreamDefaultController<Uint8Array>;
  const body = new ReadableStream<Uint8Array>({ start: (controller) => void (out = controller) });
  return {
    answer: () => new Response(body),
    send: (chunk: string) => out.enqueue(new TextEncoder().encode(chunk)),
    drop: () => out.error(new TypeError("terminated")),
  };
}

test("shows the report, the facts behind it and all the data", async () => {
  show();
  expect(await screen.findByRole("heading", { level: 1, name: "Dune report" })).toBeInTheDocument();
  expect(document.title).toBe("Dune report · Acme");
  expect(screen.getByRole("link", { name: "Open Library" })).toHaveAttribute("href", "https://books.example.com/dune");
  expect(document.querySelector("time")).toHaveAttribute("datetime", "2026-05-01T09:59:00Z");
  expect(screen.getByText(/A long book/).textContent).toBe("A long book.\nStill popular.");
  const finding = screen.getByRole("heading", { name: "Length" }).closest("li")!;
  expect(within(finding).getAllByRole("term").map((term) => term.textContent)).toEqual(["Pages", "Awards"]);
  expect(within(finding).getAllByRole("definition").map((value) => value.textContent)).toEqual(["412 pages", "0"]);
  await userEvent.click(screen.getByText("All data"));
  expect(screen.getByRole("row", { name: "Pages 412 pages" })).toBeInTheDocument();
  expect(screen.getByRole("row", { name: "Awards 0" })).toBeInTheDocument();
  expect(screen.getByText("Book data may be old.")).toBeInTheDocument();
  expect(said()).toEqual(["You: Is it good?", "Assistant: <b>Yes</b>"]);
});

test("keeps what the code worked out apart from what the AI found", async () => {
  show();
  const found = await screen.findByRole("region", { name: "What the AI found" });
  expect(within(found).getByText(/A long book/)).toBeInTheDocument();
  expect(within(found).getByRole("heading", { level: 3, name: "Length" })).toBeInTheDocument();
  expect(within(found).queryByText("Longest part")).not.toBeInTheDocument();
  const worked = screen.getByRole("region", { name: "Worked out from the data" });
  expect(within(worked).getByRole("term")).toHaveTextContent("Longest part");
  expect(within(worked).getByRole("definition")).toHaveTextContent("Parts one and two, 200 pages each");
  expect(within(worked).queryByRole("heading", { name: "Length" })).not.toBeInTheDocument();
});

test("has no worked out section when the source gives nothing to compare", async () => {
  show({}, { snapshot: { ...insight.snapshot, highlights: [] } });
  await input();
  expect(screen.queryByRole("heading", { name: "Worked out from the data" })).not.toBeInTheDocument();
  expect(screen.getByRole("region", { name: "What the AI found" })).toBeInTheDocument();
});

test("leaves out the notice when there is none", async () => {
  show({}, { notice: null });
  await input();
  expect(screen.queryByText("Book data may be old.")).not.toBeInTheDocument();
});

test("shows the answer as it arrives, then the saved messages", async () => {
  const reply = held();
  const calls = show({ [chat]: reply.answer });
  await ask("  Why?  ");
  expect(said().slice(2)).toEqual(["You: Why?", "Assistant: Writing"]);
  expect(screen.getByRole("log")).toHaveAttribute("aria-busy", "true");
  expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Who wrote it?" })).toBeDisabled();
  await ask("Again?");
  expect(await input()).toHaveValue("");
  expect(calls.filter((call) => call.route === chat)).toHaveLength(1);
  reply.send(event("text", { text: "Because" }));
  await waitFor(() => expect(said().at(-1)).toBe("Assistant: Because"));
  reply.send(event("done", { messages: [message("m3", "user", "Why?"), message("m4", "assistant", "Because it is.")] }));
  await waitFor(() => expect(said().slice(2)).toEqual(["You: Why?", "Assistant: Because it is."]));
  expect(screen.getByRole("log")).toHaveAttribute("aria-busy", "false");
  expect(await input()).toHaveValue("");
  expect(calls.at(-1)?.body).toEqual({ content: "Why?" });
});

test("sends a suggestion at once", async () => {
  show({ [chat]: answered("Who wrote it?", "Herbert.") });
  await userEvent.click(await screen.findByRole("button", { name: "Who wrote it?" }));
  await waitFor(() => expect(said().at(-1)).toBe("Assistant: Herbert."));
});

test("does not send an empty question and limits its length", async () => {
  const calls = show();
  await ask("   ");
  expect(calls.map((call) => call.route)).not.toContain(chat);
  expect(await input()).toHaveAttribute("maxlength", "2000");
});

test("keeps the question after a failure so it can be sent again", async () => {
  const reply = held();
  show({ [chat]: [reply.answer, answered("Why?", "Because.")] });
  await ask("Why?");
  reply.send(event("text", { text: "Bec" }));
  await waitFor(() => expect(said().at(-1)).toBe("Assistant: Bec"));
  reply.drop();
  expect(await screen.findByRole("alert")).toHaveTextContent("The connection was lost before the answer finished.");
  expect(said()).toHaveLength(2);
  expect(await input()).toHaveValue("Why?");
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
  await waitFor(() => expect(said().at(-1)).toBe("Assistant: Because."));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("keeps a suggestion that was refused", async () => {
  show({ [chat]: () => json({ detail: "You reached today's limit." }, 429) });
  await userEvent.click(await screen.findByRole("button", { name: "Who wrote it?" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("You reached today's limit.");
  expect(await input()).toHaveValue("Who wrote it?");
});

test("an expired session goes to log in", async () => {
  show({ [chat]: () => json({ detail: "Log in first." }, 401) });
  await ask("Why?");
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
});

test("stops reading when the page is left", async () => {
  const reply = held();
  const calls = show({ [chat]: reply.answer });
  await ask("Why?");
  cleanup();
  expect(calls.at(-1)?.signal?.aborted).toBe(true);
  reply.drop();
});

test("is not found for an unknown or foreign id", async () => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  url.id = "nope";
  open(
    <Boundary>
      <Detail />
    </Boundary>,
    { "GET /api/insights/nope": () => json({ detail: "Not found." }, 404) },
  );
  expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
});

test("does not exist when insights are off", async () => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  open(
    <Boundary>
      <Detail />
    </Boundary>,
    { "GET /api/config": () => json({ ...config, insights: false }) },
  );
  expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
});

test("sends a signed out visitor to log in", async () => {
  open(<Detail />, { "GET /api/auth/me": signedOut });
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
});

test("shows why the insight could not load", async () => {
  show({ "GET /api/insights/i1": () => json({ detail: "The database is down." }, 500) });
  expect(await screen.findByRole("alert")).toHaveTextContent("The database is down.");
});

test.each([
  ["answered", answered("Who wrote it?", "Herbert.")],
  ["refused", () => json({ detail: "You reached today's limit." }, 429)],
])("keeps the typed draft when a suggestion is %s", async (_name, reply) => {
  show({ [chat]: reply });
  await userEvent.type(await input(), "My own question");
  await userEvent.click(screen.getByRole("button", { name: "Who wrote it?" }));
  await waitFor(() => expect(screen.getByRole("button", { name: "Send" })).toBeEnabled());
  expect(await input()).toHaveValue("My own question");
});

test("a finding without evidence has no evidence list", () => {
  const { container } = render(
    <ul>
      <Finding title="Quiet" detail="Nothing to show." evidence={[]} />
    </ul>,
  );
  expect(screen.getByRole("heading", { name: "Quiet" })).toBeInTheDocument();
  expect(container.querySelector("dl")).toBeNull();
});

test("a finding with many facts shows four and folds the rest away", async () => {
  const evidence = Array.from({ length: 6 }, (_, n) => ({ key: `k${n}`, label: `Fact ${n}`, value: `${n}`, unit: null }));
  render(
    <ul>
      <Finding title="Long" detail="Many numbers." evidence={evidence} />
    </ul>,
  );
  expect(screen.getByText("Fact 3")).toBeVisible();
  expect(screen.getByText("Fact 4")).not.toBeVisible();
  await userEvent.click(screen.getByText("2 more"));
  expect(screen.getByText("Fact 5")).toBeVisible();
});

test("an answer never shows the marks of bold text", async () => {
  open(<Detail />, {
    "GET /api/insights/i1": () => json({ ...insight, messages: [message("m1", "assistant", "Go on **Tuesday**.")] }),
  });
  expect(await screen.findByText("Go on Tuesday.")).toBeInTheDocument();
});
