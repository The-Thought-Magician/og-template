import { act, fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import Boards from "@/app/boards/page";
import { config, json, open } from "./server";

type Routes = Parameters<typeof open>[1];

const on = () => json({ ...config, boards: true });
const refused = (status: number, detail: string) => () => json({ detail }, status);

const crew = { id: "t1", name: "Crew", role: "owner", pro: false };
const plan = { id: "b1", title: "Plan", colour: "blue", archived: false };
const made = { id: "b9", title: "Plan copy", colour: "green", archived: false };
const counts = { lists: 3, cards: 12, comments: 4, links: 2 };

const info = (team: object) => json({ ...team, limits: null, people: [], invites: [] });

/** The overview with Crew, an owner's team: its boards and templates are read, and the import is there. */
function overview(routes: Routes = {}) {
  return open(<Boards />, {
    "GET /api/config": on,
    "GET /api/teams": () => json([crew]),
    "GET /api/teams/t1": () => info(crew),
    "GET /api/teams/t1/boards": () => json([plan]),
    "GET /api/teams/t1/templates": () => json({ ours: [], team: [] }),
    ...routes,
  });
}

/** Crew's section once its boards are read, so that the import is there. */
const region = async () => {
  const area = within(await screen.findByRole("region", { name: "Crew" }));
  await area.findByRole("link", { name: "Plan" });
  return area;
};
const sent = (calls: ReturnType<typeof open>, route: string) => calls.filter((call) => call.route === route);

/** A file that claims to be the given size, without holding that many bytes. */
function sized(bytes: number) {
  const file = new File(["{}"], "board.json", { type: "application/json" });
  Object.defineProperty(file, "size", { value: bytes });
  return file;
}

const chosen = async (file: File) => {
  const area = await region();
  await userEvent.upload(area.getByLabelText("Trello file"), file);
  return area;
};

test("a member sees the import, closed, with its steps and what is left out", async () => {
  overview();
  const area = await region();
  expect(area.getByText("Import from Trello")).toBeInTheDocument();
  expect(area.getByText(/latest 1,000 actions/)).toBeInTheDocument();
  expect(area.getByText(/Print, export and share/)).toBeInTheDocument();
  expect(area.getByText(/People are not matched to accounts/)).toBeInTheDocument();
});

test("a file over 20 MB is refused before it is sent", async () => {
  const calls = overview();
  const area = await chosen(sized(20 * 1024 * 1024 + 1));
  await userEvent.click(area.getByRole("button", { name: "Import the board" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("That file is larger than 20 MB.");
  expect(sent(calls, "POST /api/teams/t1/import/trello")).toHaveLength(0);
});

test("a file of exactly 20 MB is sent", async () => {
  const calls = overview({ "POST /api/teams/t1/import/trello": () => json({ board: made, counts, left_out: {} }, 201) });
  const area = await chosen(sized(20 * 1024 * 1024));
  await userEvent.click(area.getByRole("button", { name: "Import the board" }));
  await screen.findByRole("status");
  expect(sent(calls, "POST /api/teams/t1/import/trello")).toHaveLength(1);
});

test("sends the file as JSON, then says what came over and links to the board", async () => {
  const calls = overview({
    "POST /api/teams/t1/import/trello": () => json({ board: made, counts, left_out: { repeated: 2, cut: 1 } }, 201),
  });
  const area = await chosen(new File(['{"name":"Imported"}'], "board.json", { type: "application/json" }));
  await userEvent.click(area.getByRole("button", { name: "Import the board" }));
  const status = await screen.findByRole("status");
  expect(status).toHaveTextContent("Imported Plan copy.");
  expect(status).toHaveTextContent("3 lists, 12 cards, 4 comments and 2 links came over.");
  expect(area.getByRole("link", { name: "Open the board" })).toHaveAttribute("href", "/boards/b9");
  expect(area.getByText("2 items had an id that came up before and were left out.")).toBeInTheDocument();
  expect(area.getByText("1 text was longer than our limit and was cut to length.")).toBeInTheDocument();
  const body = sent(calls, "POST /api/teams/t1/import/trello")[0].body;
  expect(body).toBeInstanceOf(Blob);
  expect(sent(calls, "GET /api/teams/t1/boards").length).toBeGreaterThan(1);
});

test("says nothing is left out when the import left nothing out", async () => {
  overview({ "POST /api/teams/t1/import/trello": () => json({ board: made, counts, left_out: {} }, 201) });
  const area = await chosen(new File(["{}"], "board.json"));
  await userEvent.click(area.getByRole("button", { name: "Import the board" }));
  await screen.findByRole("status");
  expect(area.queryByText(/left out/)).toBeNull();
  expect(area.queryByText(/cut to length/)).toBeNull();
});

test("shows why a file is not a Trello export", async () => {
  overview({ "POST /api/teams/t1/import/trello": refused(422, "That file is not a Trello export.") });
  const area = await chosen(new File(["[]"], "board.json"));
  await userEvent.click(area.getByRole("button", { name: "Import the board" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("That file is not a Trello export.");
});

test("sends nothing when no file is chosen", async () => {
  const calls = overview();
  const area = await region();
  await userEvent.click(area.getByRole("button", { name: "Import the board" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Choose a file first.");
  expect(sent(calls, "POST /api/teams/t1/import/trello")).toHaveLength(0);
});

test("choosing no file again clears the one chosen before", async () => {
  const calls = overview();
  const area = await region();
  await userEvent.upload(area.getByLabelText("Trello file"), new File(["{}"], "board.json"));
  fireEvent.change(area.getByLabelText("Trello file"), { target: { files: [] } });
  await userEvent.click(area.getByRole("button", { name: "Import the board" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Choose a file first.");
  expect(sent(calls, "POST /api/teams/t1/import/trello")).toHaveLength(0);
});

test("says it is importing while the file is sent, and keeps the button off", async () => {
  let release!: (response: Response) => void;
  const waiting = new Promise<Response>((resolve) => {
    release = resolve;
  });
  overview({ "POST /api/teams/t1/import/trello": () => waiting });
  const area = await chosen(new File(["{}"], "board.json"));
  await userEvent.click(area.getByRole("button", { name: "Import the board" }));
  expect(await screen.findByRole("status")).toHaveTextContent("Importing the board.");
  expect(area.getByRole("button", { name: "Import the board" })).toBeDisabled();
  await act(async () => release(json({ board: made, counts, left_out: {} }, 201)));
});

test("a viewer sees no import", async () => {
  overview({
    "GET /api/teams": () => json([{ ...crew, role: "viewer" }]),
    "GET /api/teams/t1": () => info({ ...crew, role: "viewer" }),
  });
  await region();
  expect(screen.queryByText("Import from Trello")).toBeNull();
});
