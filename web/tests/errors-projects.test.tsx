import { act, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import ErrorsPage from "@/app/errors/page";
import { json, open, signedOut } from "./server";

const project = { id: "p1", name: "Web app", dsn: "https://key123@errors.example.com/p1", created_at: "2026-12-01T10:00:00Z", revoked_at: null };
const old = { id: "p0", name: "Old app", dsn: null, created_at: "2026-11-01T10:00:00Z", revoked_at: "2026-12-02T10:00:00Z" };
const group = { id: "g1", title: "ValueError: bad input", kind: "exception", culprit: "app/x.py in f", level: "error", status: "open", count: 3, first_seen: "2026-12-29T08:00:00Z", last_seen: "2026-12-30T08:00:00Z", last_release: "1.2.0" };
const other = { id: "g2", title: "KeyError: 'token'", kind: "exception", culprit: "", level: "warning", status: "open", count: 1, first_seen: "2026-12-29T09:00:00Z", last_seen: "2026-12-29T09:00:00Z", last_release: null };
const list = "GET /api/errors/projects";
const groups = (id: string, status = "open") => `GET /api/errors/projects/${id}/groups?status=${status}`;
const page = (groups: object[], next: string | null = null) => json({ groups, next });
const before = "2026-12-30T08:00:00Z";

test("a visitor who may not read the errors sees that the page is not here", async () => {
  open(<ErrorsPage />, { [list]: () => json({ detail: "Not Found" }, 404) });
  expect(await screen.findByRole("alert")).toHaveTextContent("This page is not here.");
});

test("an expired session says so", async () => {
  open(<ErrorsPage />, { [list]: signedOut });
  expect(await screen.findByRole("alert")).toHaveTextContent("Log in first.");
});

test("the page says it is loading until the projects come", async () => {
  open(<ErrorsPage />, { [list]: () => new Promise<Response>(() => {}) });
  expect(await screen.findByRole("status")).toHaveTextContent("Loading");
});

test("with no project yet, the page asks for one and shows no errors", async () => {
  open(<ErrorsPage />, { [list]: () => json([]) });
  expect(await screen.findByText(/No project yet. Make one for each app that sends errors./)).toBeInTheDocument();
  expect(screen.queryByRole("tablist")).toBeNull();
});

test("a failed project list shows the reason", async () => {
  open(<ErrorsPage />, { [list]: () => json({ detail: "Try again later." }, 500) });
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again later.");
});

test("each project shows its DSN, and a revoked one is marked and has none", async () => {
  open(<ErrorsPage />, { [list]: () => json([project, old]), [groups("p1")]: () => page([]) });
  expect(await screen.findByText("DSN: https://key123@errors.example.com/p1")).toBeInTheDocument();
  expect(screen.getByText("Revoked")).toBeInTheDocument();
  expect(screen.getAllByText(/^DSN:/)).toHaveLength(1);
});

test("a revoked project is listed but not opened when no project is live", async () => {
  open(<ErrorsPage />, { [list]: () => json([old]) });
  expect(await screen.findByRole("button", { name: "Old app" })).toBeInTheDocument();
  expect(screen.queryByRole("tablist")).toBeNull();
});

test("the first live project's open errors are listed, each linked to its page", async () => {
  open(<ErrorsPage />, { [list]: () => json([old, project]), [groups("p1")]: () => page([group]) });
  const link = await screen.findByRole("link", { name: /ValueError: bad input/ });
  expect(link).toHaveAttribute("href", "/errors/g1");
  expect(link).toHaveTextContent("error · 3 events · last");
  expect(link).toHaveTextContent("1.2.0");
});

test("one event is said in the singular, and a group with no release shows none", async () => {
  open(<ErrorsPage />, { [list]: () => json([project]), [groups("p1")]: () => page([other]) });
  const link = await screen.findByRole("link", { name: /KeyError/ });
  expect(link).toHaveTextContent("warning · 1 event · last");
  expect(link).not.toHaveTextContent("1.2.0");
});

test("a failed list of errors shows the reason in that project", async () => {
  open(<ErrorsPage />, { [list]: () => json([project]), [groups("p1")]: () => json({ detail: "Errors are not here." }, 500) });
  expect(await screen.findByRole("alert")).toHaveTextContent("Errors are not here.");
});

test("picking a project lists its own errors", async () => {
  const user = userEvent.setup();
  open(<ErrorsPage />, { [list]: () => json([project, old]), [groups("p1")]: () => page([group]), [groups("p0")]: () => page([other]) });
  await user.click(await screen.findByRole("button", { name: "Old app" }));
  expect(await screen.findByRole("link", { name: /KeyError/ })).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: /ValueError/ })).toBeNull();
});

test("each status lists its own errors, and says so when there are none", async () => {
  const user = userEvent.setup();
  open(<ErrorsPage />, { [list]: () => json([project]), [groups("p1")]: () => page([group]), [groups("p1", "resolved")]: () => page([]) });
  await user.click(await screen.findByRole("tab", { name: "Resolved" }));
  expect(screen.getByRole("tab", { name: "Resolved" })).toHaveAttribute("aria-selected", "true");
  expect(await screen.findByText("No resolved errors.")).toBeInTheDocument();
});

test("show more adds the next page, from the time the server gave", async () => {
  const user = userEvent.setup();
  open(<ErrorsPage />, {
    [list]: () => json([project]),
    [groups("p1")]: () => page([group], before),
    [`${groups("p1")}&before=${encodeURIComponent(before)}`]: () => page([other]),
  });
  await user.click(await screen.findByRole("button", { name: "Show more" }));
  expect(await screen.findByRole("link", { name: /KeyError/ })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: /ValueError/ })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
});

test("a failed show more says why and keeps the errors already shown", async () => {
  const user = userEvent.setup();
  open(<ErrorsPage />, {
    [list]: () => json([project]),
    [groups("p1")]: () => page([group], before),
    [`${groups("p1")}&before=${encodeURIComponent(before)}`]: () => json({ detail: "Try again later." }, 500),
  });
  await user.click(await screen.findByRole("button", { name: "Show more" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again later.");
  expect(screen.getByRole("link", { name: /ValueError/ })).toBeInTheDocument();
});

test("a failed status change says why, and the reason clears on the next status", async () => {
  const user = userEvent.setup();
  open(<ErrorsPage />, {
    [list]: () => json([project]),
    [groups("p1")]: [() => page([group]), () => page([group])],
    [groups("p1", "resolved")]: () => json({ detail: "Could not load." }, 500),
  });
  await user.click(await screen.findByRole("tab", { name: "Resolved" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not load.");
  await user.click(screen.getByRole("tab", { name: "Open" }));
  expect(await screen.findByRole("link", { name: /ValueError/ })).toBeInTheDocument();
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a reply for a status the owner has left is not shown", async () => {
  const user = userEvent.setup();
  const answers: ((answer: Response) => void)[] = [];
  open(<ErrorsPage />, {
    [list]: () => json([project]),
    [groups("p1")]: () => new Promise<Response>((done) => answers.push(done)),
    [groups("p1", "resolved")]: () => page([other]),
  });
  await user.click(await screen.findByRole("tab", { name: "Resolved" }));
  expect(await screen.findByRole("link", { name: /KeyError/ })).toBeInTheDocument();
  await act(async () => answers[0](page([group])));
  expect(screen.queryByRole("link", { name: /ValueError/ })).toBeNull();
  expect(screen.getByRole("link", { name: /KeyError/ })).toBeInTheDocument();
});

test("a failure that arrives for a status the owner has left is not shown", async () => {
  const user = userEvent.setup();
  const answers: ((answer: Response) => void)[] = [];
  open(<ErrorsPage />, {
    [list]: () => json([project]),
    [groups("p1")]: () => new Promise<Response>((done) => answers.push(done)),
    [groups("p1", "resolved")]: () => page([other]),
  });
  await user.click(await screen.findByRole("tab", { name: "Resolved" }));
  expect(await screen.findByRole("link", { name: /KeyError/ })).toBeInTheDocument();
  await act(async () => answers[0](json({ detail: "Too late." }, 500)));
  expect(screen.queryByRole("alert")).toBeNull();
});

test("a new project is listed with its DSN, and its errors are opened", async () => {
  const user = userEvent.setup();
  const made = { id: "p2", name: "Shop", dsn: "https://k@errors.example.com/p2", created_at: "2026-12-31T10:00:00Z", revoked_at: null };
  const calls = open(<ErrorsPage />, {
    [list]: () => json([]),
    "POST /api/errors/projects": () => json(made, 201),
    [groups("p2")]: () => page([]),
  });
  await user.type(await screen.findByRole("textbox", { name: "Project name" }), "Shop");
  await user.click(screen.getByRole("button", { name: "New project" }));
  expect(await screen.findByText("DSN: https://k@errors.example.com/p2")).toBeInTheDocument();
  expect(await screen.findByText("No open errors.")).toBeInTheDocument();
  expect(screen.getByRole("textbox", { name: "Project name" })).toHaveValue("");
  expect(calls).toContainEqual(expect.objectContaining({ route: "POST /api/errors/projects", body: { name: "Shop" } }));
});

test("a blank name is not sent", async () => {
  const user = userEvent.setup();
  const calls = open(<ErrorsPage />, { [list]: () => json([]) });
  await user.type(await screen.findByRole("textbox", { name: "Project name" }), "   ");
  await user.click(screen.getByRole("button", { name: "New project" }));
  expect(calls.some((call) => call.route.startsWith("POST"))).toBe(false);
});

test("a project that is not saved says why", async () => {
  const user = userEvent.setup();
  open(<ErrorsPage />, { [list]: () => json([]), "POST /api/errors/projects": () => json({ detail: "The name is taken." }, 422) });
  await user.type(await screen.findByRole("textbox", { name: "Project name" }), "Shop");
  await user.click(screen.getByRole("button", { name: "New project" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("The name is taken.");
});

test("a project with no public address says how to get its DSN, and shows none", async () => {
  open(<ErrorsPage />, { [list]: () => json([{ ...project, dsn: null }]), [groups("p1")]: () => page([]) });
  expect(await screen.findByText("Set ERRORS_PUBLIC_URL to get this project's DSN.")).toBeInTheDocument();
  expect(screen.queryByText(/^DSN:/)).toBeNull();
});

test("pressing the status that is already shown asks the server for nothing", async () => {
  const user = userEvent.setup();
  const calls = open(<ErrorsPage />, { [list]: () => json([project]), [groups("p1")]: () => page([group]) });
  await user.click(await screen.findByRole("tab", { selected: true }));
  expect(calls.filter((call) => call.route === groups("p1"))).toHaveLength(1);
});
