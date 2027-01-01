import { act, cleanup, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, expect, test, vi } from "vitest";
import Files from "@/app/files/page";
import { Header } from "@/components/header";
import { fileSize } from "@/lib/files";
import { router } from "./navigation";
import { Boundary, config, json, notFoundDigest, open, signedOut } from "./server";

/** Stands for the browser's upload to the storage. A test ends each one itself. */
class Sent {
  static all: Sent[] = [];
  upload: { onprogress?: (event: { loaded: number; total: number }) => void } = {};
  headers: Record<string, string> = {};
  method = "";
  url = "";
  body: unknown;
  status = 0;
  onload = () => {};
  onerror = () => {};
  onabort = () => {};
  constructor() {
    Sent.all.push(this);
  }
  open(method: string, url: string) {
    this.method = method;
    this.url = url;
  }
  setRequestHeader(name: string, value: string) {
    this.headers[name] = value;
  }
  send(body: unknown) {
    this.body = body;
  }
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

const notes = { id: "f1", name: "notes.txt", size: 1536, type: "text/plain", created_at: "2026-05-01T10:00:00Z" };
const photo = { id: "f2", name: "photo.png", size: 0, type: "image/png", created_at: "2026-05-02T10:00:00Z" };
const list = (files: object[] = [notes]) => () =>
  json({ files, used_bytes: 1536, max_total_bytes: 1073741824, max_file_bytes: 104857600 });
const started = () =>
  json({ file: notes, upload: { url: "https://storage.test/files/1?sig=x", headers: { "Content-Type": "text/plain" } } }, 201);
const done = () => new Response(null, { status: 204 });
const withFiles = () => json({ ...config, files: true });

function show(routes: Parameters<typeof open>[1] = {}) {
  return open(<Files />, { "GET /api/config": withFiles, "GET /api/files": list(), ...routes });
}

async function choose(file = new File(["hello"], "notes.txt", { type: "text/plain" })) {
  await userEvent.click(await screen.findByRole("button", { name: "Upload a file" }));
  await userEvent.upload(await screen.findByLabelText("Choose a file"), file);
  await userEvent.click(screen.getByRole("button", { name: "Upload" }));
  await waitFor(() => expect(Sent.all).toHaveLength(1));
  return Sent.all[0];
}

test("writes sizes in words people know", () => {
  expect([0, 1, 1023, 1024, 1536, 1048576, 104857600, 1073741824].map(fileSize)).toEqual([
    "0 bytes",
    "1 byte",
    "1023 bytes",
    "1 KB",
    "1.5 KB",
    "1 MB",
    "100 MB",
    "1 GB",
  ]);
});

test("sends a signed out visitor to log in", async () => {
  open(<Files />, { "GET /api/config": withFiles, "GET /api/auth/me": signedOut });
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
});

test("does not exist while files are off", async () => {
  vi.spyOn(console, "error").mockImplementation(() => {});
  open(
    <Boundary>
      <Files />
    </Boundary>,
    { "GET /api/config": () => json({ ...config, files: false }) },
  );
  expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
});

test.each([true, false])("the header links to files only when they are on: %s", async (on) => {
  open(<Header />, { "GET /api/config": () => json({ ...config, files: on }) });
  await screen.findByRole("link", { name: "Account" });
  expect(screen.queryByRole("link", { name: "Files" }) !== null).toBe(on);
});

test("lists the files with their sizes and the space used", async () => {
  show({ "GET /api/files": list([notes, photo]) });
  const first = (await screen.findByText("notes.txt")).closest("li")!;
  expect(first).toHaveTextContent("1.5 KB");
  expect(first.querySelector("time")).toHaveAttribute("dateTime", notes.created_at);
  expect(screen.getByText("photo.png").closest("li")).toHaveTextContent("0 bytes");
  expect(screen.getByText("Up to 100 MB each. 1.5 KB of 1 GB used.")).toBeInTheDocument();
  expect(document.title).toBe("Files · Acme");
});

test("says when there are no files", async () => {
  show({ "GET /api/files": list([]) });
  expect(await screen.findByText("No files yet. Files you upload will be listed here.")).toBeInTheDocument();
});

test("says why the files could not load", async () => {
  show({ "GET /api/files": () => json({ detail: "The database is down." }, 500) });
  expect(await screen.findByRole("alert")).toHaveTextContent("The database is down.");
  expect(screen.queryByRole("status", { name: "Loading" })).not.toBeInTheDocument();
});

test("uploads a file to the storage, shows progress, then lists it", async () => {
  const calls = show({
    "GET /api/files": [list([]), list([notes])],
    "POST /api/files": started,
    "POST /api/files/f1/finish": () => json(notes),
  });
  const sent = await choose();
  expect([sent.method, sent.url, sent.headers]).toEqual([
    "PUT",
    "https://storage.test/files/1?sig=x",
    { "Content-Type": "text/plain" },
  ]);
  expect((sent.body as File).name).toBe("notes.txt");
  expect(calls.find((call) => call.route === "POST /api/files")?.body).toEqual({
    name: "notes.txt",
    size: 5,
    type: "text/plain",
  });
  expect(screen.getByRole("status")).toHaveTextContent("Uploading notes.txt");
  expect(screen.getByRole("button", { name: "Upload" })).toBeDisabled();
  sent.progress(2, 5);
  const bar = screen.getByRole("progressbar", { name: "Upload progress" });
  expect(bar).toHaveAttribute("value", "40");
  expect(screen.getByText("40%")).toBeInTheDocument();
  sent.answer(200);
  expect(await screen.findByText("notes.txt", { selector: "li *" })).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("Uploaded notes.txt.");
  expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
});

test("an empty file has no progress to divide", async () => {
  show({ "POST /api/files": started, "POST /api/files/f1/finish": () => json(notes) });
  const sent = await choose(new File([], "empty"));
  sent.progress(0, 0);
  expect(screen.getByRole("progressbar")).toHaveAttribute("value", "100");
  sent.answer(200);
});

test("says why an upload cannot start", async () => {
  show({ "POST /api/files": () => json({ detail: "This file is too large. The limit is 100 MB." }, 413) });
  await userEvent.click(await screen.findByRole("button", { name: "Upload a file" }));
  await userEvent.upload(await screen.findByLabelText("Choose a file"), new File(["x"], "big"));
  await userEvent.click(screen.getByRole("button", { name: "Upload" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This file is too large. The limit is 100 MB.");
  expect(Sent.all).toHaveLength(0);
});

test.each([
  ["refuses it", (sent: Sent) => sent.answer(403), "The storage refused the upload. Try again."],
  ["cannot be reached", (sent: Sent) => sent.fail(), "Could not reach the storage. Check your connection and try again."],
])("removes the started file when the storage %s", async (_name, end, message) => {
  const calls = show({ "POST /api/files": started, "DELETE /api/files/f1": done });
  end(await choose());
  expect(await screen.findByRole("alert")).toHaveTextContent(message);
  expect(calls.map((call) => call.route)).toContain("DELETE /api/files/f1");
  expect(screen.getByRole("button", { name: "Upload" })).toBeEnabled();
});

test("an upload can be cancelled", async () => {
  const calls = show({ "POST /api/files": started, "DELETE /api/files/f1": () => json({ detail: "Gone." }, 404) });
  await choose();
  await userEvent.click(screen.getByRole("button", { name: "Cancel upload" }));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Upload cancelled."));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  expect(calls.map((call) => call.route)).toContain("DELETE /api/files/f1");
});

test("leaving the page stops the upload", async () => {
  const calls = show({ "POST /api/files": started, "DELETE /api/files/f1": done });
  const sent = await choose();
  const abort = vi.spyOn(sent, "abort");
  cleanup();
  expect(abort).toHaveBeenCalled();
  await waitFor(() => expect(calls.map((call) => call.route)).toContain("DELETE /api/files/f1"));
});

test("says when the server does not accept what arrived", async () => {
  const calls = show({
    "POST /api/files": started,
    "POST /api/files/f1/finish": () => json({ detail: "The upload is not the file you chose. It was removed." }, 400),
  });
  (await choose()).answer(200);
  expect(await screen.findByRole("alert")).toHaveTextContent("It was removed.");
  expect(calls.map((call) => call.route)).not.toContain("DELETE /api/files/f1");
});

test("downloads through an address the server makes", async () => {
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  show({ "GET /api/files/f1/download": () => json({ url: "https://storage.test/files/1?sig=y" }) });
  await userEvent.click(await screen.findByRole("button", { name: "Download notes.txt" }));
  await waitFor(() => expect(click).toHaveBeenCalled());
  expect((click.mock.contexts[0] as HTMLAnchorElement).href).toBe("https://storage.test/files/1?sig=y");
});

test("says why a download failed", async () => {
  show({ "GET /api/files/f1/download": () => json({ detail: "Storage did not answer. Try again." }, 502) });
  await userEvent.click(await screen.findByRole("button", { name: "Download notes.txt" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Storage did not answer. Try again.");
});

test("asks before deleting, and keeps the file when told to", async () => {
  const calls = show();
  await userEvent.click(await screen.findByRole("button", { name: "Delete notes.txt" }));
  const question = screen.getByRole("group", { name: "Delete notes.txt? This cannot be undone." });
  expect(within(question).getByRole("button", { name: "Keep it" })).toHaveFocus();
  await userEvent.click(within(question).getByRole("button", { name: "Keep it" }));
  expect(screen.queryByRole("group")).not.toBeInTheDocument();
  expect(screen.getByRole("button", { name: "Delete notes.txt" })).toHaveFocus();
  expect(calls.map((call) => call.route)).not.toContain("DELETE /api/files/f1");
});

test("deletes after a yes and moves focus to the list", async () => {
  show({ "GET /api/files": [list([notes]), list([])], "DELETE /api/files/f1": done });
  await userEvent.click(await screen.findByRole("button", { name: "Delete notes.txt" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByText("No files yet. Files you upload will be listed here.")).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("Deleted notes.txt.");
  expect(screen.getByRole("heading", { name: "Your files" })).toHaveFocus();
});

test("says why a delete failed", async () => {
  show({ "DELETE /api/files/f1": () => json({ detail: "That file does not exist." }, 404) });
  await userEvent.click(await screen.findByRole("button", { name: "Delete notes.txt" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("That file does not exist.");
});

test("the upload row opens and closes from its button, and stays open while a file is sent", async () => {
  const calls = show({ "POST /api/files": started, "POST /api/files/f1/finish": () => json(notes) });
  const head = await screen.findByRole("button", { name: "Upload a file" });
  expect(head).toHaveAttribute("aria-expanded", "false");
  expect(screen.queryByLabelText("Choose a file")).toBeNull();
  await userEvent.click(head);
  expect(head).toHaveAttribute("aria-expanded", "true");
  await userEvent.upload(screen.getByLabelText("Choose a file"), new File(["hello"], "notes.txt", { type: "text/plain" }));
  await userEvent.click(screen.getByRole("button", { name: "Upload" }));
  await waitFor(() => expect(Sent.all).toHaveLength(1));
  // No closing while a file is sent: the upload keeps its row.
  expect(head).toBeDisabled();
  Sent.all[0].answer(200);
  expect(await screen.findByRole("status")).toHaveTextContent("Uploaded notes.txt.");
  await waitFor(() => expect((screen.getByLabelText("Choose a file") as HTMLInputElement).value).toBe(""));
  await userEvent.click(head);
  expect(screen.queryByLabelText("Choose a file")).toBeNull();
  expect(calls.map((call) => call.route)).toContain("POST /api/files/f1/finish");
});

test("searches the files by name, whatever the capitals, and says when none has the name", async () => {
  show({ "GET /api/files": list([notes, photo]) });
  const search = await screen.findByLabelText("Search files");
  await userEvent.type(search, "PHO");
  expect(screen.getByText("photo.png")).toBeInTheDocument();
  expect(screen.queryByText("notes.txt")).toBeNull();
  await userEvent.clear(search);
  await userEvent.type(search, "zzz");
  expect(screen.getByText("No file has that name.")).toBeInTheDocument();
  expect(screen.queryByRole("listitem")).toBeNull();
});
