import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { beforeEach, expect, test, vi } from "vitest";
import { CardDialog } from "@/components/boards/card-dialog";
import { SessionProvider } from "@/components/session";
import type { Board, Card } from "@/lib/api";
import { config, json, serve, user } from "./server";

/** Stands for the browser's upload to the storage. A test answers each one itself. */
class Sent {
  static all: Sent[] = [];
  upload: { onprogress?: (event: { loaded: number; total: number }) => void } = {};
  onload = () => {};
  onerror = () => {};
  onabort = () => {};
  status = 0;
  constructor() {
    Sent.all.push(this);
  }
  open() {}
  setRequestHeader() {}
  send() {}
  abort() {
    this.onabort();
  }
  progress(loaded: number, total: number) {
    act(() => this.upload.onprogress?.({ loaded, total }));
  }
  answer(status: number) {
    this.status = status;
    act(() => this.onload());
  }
  fail() {
    act(() => this.onerror());
  }
}

beforeEach(() => {
  Sent.all = [];
  vi.stubGlobal("XMLHttpRequest", Sent);
});

const people = [{ user_id: "u1", name: "Ada", email: "ada@example.com", role: "owner" as const }];
const plan: Board = {
  id: "b1",
  title: "Plan",
  colour: "blue",
  archived: false,
  template: false,
  shared: false,
  team_id: "t1",
  role: "member",
  lists: [{ id: "l1", title: "To do" }],
  labels: [],
  people,
  cards: [],
};
const notes = { id: "f1", name: "notes.txt", size: 1536, type: "text/plain" };
const sheet = (over: Partial<Card> = {}): Card => ({
  id: "c1",
  list_id: "l1",
  title: "Write the plan",
  due_at: null,
  due_done: false,
  label_ids: [],
  people_ids: [],
  checklist: { done: 0, total: 0 },
  comment_count: 0,
  file_count: 1,
  has_description: false,
  board_id: "b1",
  description: "",
  archived: false,
  checklists: [],
  links: [],
  comments: [],
  files: [notes],
  activity: [],
  ...over,
});
const started = () =>
  json({ file: { id: "f9", name: "photo.png", size: 4, type: "image/png", created_at: "2026-05-02T10:00:00Z" }, upload: { url: "https://storage.test/f9?sig=x", headers: { "Content-Type": "image/png" } } }, 201);

type Props = ComponentProps<typeof CardDialog>;
type Routes = Parameters<typeof serve>[0];

const attempt = async (change: () => Promise<unknown>) => {
  try {
    await change();
    return true;
  } catch {
    return false;
  }
};
const saved = () => new Response(null, { status: 204 });
const refused = (detail: string, status: number) => () => json({ detail }, status);

function mount(routes: Routes = {}, base: Partial<Props> = {}) {
  const calls = serve({
    "GET /api/config": () => json({ ...config, files: true }),
    "GET /api/auth/me": () => json(user),
    "GET /api/teams/t1/boards": () => json([]),
    "GET /api/cards/c1": () => json(sheet()),
    ...routes,
  });
  const props: Props = { board: plan, cardId: "c1", version: 1, act: vi.fn(attempt), move: vi.fn(), onClose: vi.fn(), ...base };
  render(
    <SessionProvider>
      <CardDialog {...props} />
    </SessionProvider>,
  );
  return { calls };
}

const sent = (calls: ReturnType<typeof mount>["calls"]) => calls.filter((call) => !call.route.startsWith("GET"));
const files = () => screen.findByRole("region", { name: "Files" });
const viewer = { ...plan, role: "viewer" as const };

test("lists the files on the card with their size", async () => {
  mount();
  expect(await screen.findByText("notes.txt, 1.5 KB")).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Download notes.txt" })).toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Remove notes.txt from this card" })).toBeInTheDocument();
});

test("says when no file is on the card", async () => {
  mount({ "GET /api/cards/c1": () => json(sheet({ files: [] })) });
  expect(await files()).toHaveTextContent("No files on this card.");
});

test("downloads a file through the address the server gives", async () => {
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  mount({ "GET /api/cards/c1/files/f1/download": () => json({ url: "https://storage.test/f1?sig=y" }) });
  await userEvent.click(await screen.findByRole("button", { name: "Download notes.txt" }));
  await waitFor(() => expect(click).toHaveBeenCalled());
  expect((click.mock.contexts[0] as HTMLAnchorElement).href).toBe("https://storage.test/f1?sig=y");
});

test("says why a download failed", async () => {
  mount({ "GET /api/cards/c1/files/f1/download": refused("Storage did not answer. Try again.", 502) });
  await userEvent.click(await screen.findByRole("button", { name: "Download notes.txt" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Storage did not answer. Try again.");
});

test("takes a file off the card only, says it stays in the files, and moves focus to the files heading", async () => {
  const { calls } = mount({ "DELETE /api/cards/c1/files/f1": saved });
  await userEvent.click(await screen.findByRole("button", { name: "Remove notes.txt from this card" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Took notes.txt off this card. It is still in the files.");
  expect(sent(calls)[0].route).toBe("DELETE /api/cards/c1/files/f1");
  await waitFor(() => expect(screen.getByRole("heading", { name: "Files" })).toHaveFocus());
});

test("says why a file could not be taken off the card", async () => {
  mount({ "DELETE /api/cards/c1/files/f1": refused("Another change came first. Read the card again.", 409) });
  await userEvent.click(await screen.findByRole("button", { name: "Remove notes.txt from this card" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Another change came first.");
  expect(screen.getByText("notes.txt, 1.5 KB")).toBeInTheDocument();
});

test("says that removing a file leaves it in the files", async () => {
  mount();
  expect(await files()).toHaveTextContent("Removing a file takes it off this card only. It stays in its owner's files.");
});

test("uploads a chosen file, then attaches it to the card", async () => {
  const { calls } = mount({
    "POST /api/files": started,
    "POST /api/files/f9/finish": () => json({ id: "f9", name: "photo.png", size: 4, type: "image/png", created_at: "2026-05-02T10:00:00Z" }),
    "POST /api/cards/c1/files": saved,
  });
  const photo = new File(["data"], "photo.png", { type: "image/png" });
  await userEvent.upload(await screen.findByLabelText("Choose a file to attach"), photo);
  await userEvent.click(screen.getByRole("button", { name: "Attach the file" }));
  await waitFor(() => expect(Sent.all).toHaveLength(1));
  Sent.all[0].progress(2, 4);
  expect(screen.getByRole("progressbar", { name: "Upload progress" })).toHaveAttribute("value", "50");
  Sent.all[0].answer(200);
  expect(await screen.findByRole("status")).toHaveTextContent("Attached photo.png to this card.");
  expect(sent(calls).map((call) => call.route)).toEqual([
    "POST /api/files",
    "POST /api/files/f9/finish",
    "POST /api/cards/c1/files",
  ]);
  expect(sent(calls)[2].body).toEqual({ file_id: "f9" });
  expect(screen.getByLabelText("Choose a file to attach")).toHaveValue("");
});

test("removes the upload when the storage refuses it, and says why", async () => {
  const { calls } = mount({ "POST /api/files": started, "DELETE /api/files/f9": saved });
  await userEvent.upload(await screen.findByLabelText("Choose a file to attach"), new File(["data"], "photo.png"));
  await userEvent.click(screen.getByRole("button", { name: "Attach the file" }));
  await waitFor(() => expect(Sent.all).toHaveLength(1));
  Sent.all[0].answer(403);
  expect(await screen.findByRole("alert")).toHaveTextContent("The storage refused the upload. Try again.");
  expect(sent(calls).map((call) => call.route)).toEqual(["POST /api/files", "DELETE /api/files/f9"]);
});

test("says why the upload failed even when the upload cannot be removed", async () => {
  mount({ "POST /api/files": started, "DELETE /api/files/f9": refused("Gone.", 404) });
  await userEvent.upload(await screen.findByLabelText("Choose a file to attach"), new File(["data"], "photo.png"));
  await userEvent.click(screen.getByRole("button", { name: "Attach the file" }));
  await waitFor(() => expect(Sent.all).toHaveLength(1));
  Sent.all[0].fail();
  expect(await screen.findByRole("alert")).toHaveTextContent("Could not reach the storage.");
});

test("says that the file is still in the person's files when it could not be attached", async () => {
  mount({
    "POST /api/files": started,
    "POST /api/files/f9/finish": () => json({ id: "f9", name: "photo.png", size: 4, type: "image/png", created_at: "2026-05-02T10:00:00Z" }),
    "POST /api/cards/c1/files": refused("A card holds 50 files.", 409),
  });
  await userEvent.upload(await screen.findByLabelText("Choose a file to attach"), new File(["data"], "photo.png"));
  await userEvent.click(screen.getByRole("button", { name: "Attach the file" }));
  await waitFor(() => expect(Sent.all).toHaveLength(1));
  Sent.all[0].answer(200);
  expect(await screen.findByRole("alert")).toHaveTextContent("A card holds 50 files. It is still in your files.");
});

test("attaching again after the attach failed sends only the attach, not the upload again", async () => {
  const { calls } = mount({
    "POST /api/files": started,
    "POST /api/files/f9/finish": () => json({ id: "f9", name: "photo.png", size: 4, type: "image/png", created_at: "2026-05-02T10:00:00Z" }),
    "POST /api/cards/c1/files": [refused("A card holds 50 files.", 409), saved],
  });
  await userEvent.upload(await screen.findByLabelText("Choose a file to attach"), new File(["data"], "photo.png", { type: "image/png" }));
  await userEvent.click(screen.getByRole("button", { name: "Attach the file" }));
  await waitFor(() => expect(Sent.all).toHaveLength(1));
  Sent.all[0].answer(200);
  expect(await screen.findByRole("alert")).toHaveTextContent("A card holds 50 files. It is still in your files.");
  await userEvent.click(screen.getByRole("button", { name: "Attach the file" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Attached photo.png to this card.");
  expect(Sent.all).toHaveLength(1);
  expect(sent(calls).map((call) => call.route)).toEqual([
    "POST /api/files",
    "POST /api/files/f9/finish",
    "POST /api/cards/c1/files",
    "POST /api/cards/c1/files",
  ]);
  expect(sent(calls)[3].body).toEqual({ file_id: "f9" });
});

test("choosing another file after a failed attach uploads that file instead", async () => {
  const { calls } = mount({
    "POST /api/files": started,
    "POST /api/files/f9/finish": () => json({ id: "f9", name: "photo.png", size: 4, type: "image/png", created_at: "2026-05-02T10:00:00Z" }),
    "POST /api/cards/c1/files": refused("A card holds 50 files.", 409),
  });
  const input = await screen.findByLabelText("Choose a file to attach");
  await userEvent.upload(input, new File(["data"], "photo.png", { type: "image/png" }));
  await userEvent.click(screen.getByRole("button", { name: "Attach the file" }));
  await waitFor(() => expect(Sent.all).toHaveLength(1));
  Sent.all[0].answer(200);
  expect(await screen.findByRole("alert")).toHaveTextContent("It is still in your files.");
  await userEvent.upload(input, new File(["other"], "notes.pdf", { type: "application/pdf" }));
  await userEvent.click(screen.getByRole("button", { name: "Attach the file" }));
  await waitFor(() => expect(Sent.all).toHaveLength(2));
  expect(sent(calls).filter((call) => call.route === "POST /api/files")).toHaveLength(2);
});

test("the attach button waits for a chosen file", async () => {
  mount();
  await screen.findByLabelText("Choose a file to attach");
  expect(screen.getByRole("button", { name: "Attach the file" })).toBeDisabled();
});

test("a viewer downloads files and cannot attach or remove them", async () => {
  mount({}, { board: viewer });
  expect(await screen.findByRole("button", { name: "Download notes.txt" })).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Remove notes.txt from this card" })).toBeNull();
  expect(screen.queryByLabelText("Choose a file to attach")).toBeNull();
  expect(screen.queryByText(/Removing a file/)).toBeNull();
});
