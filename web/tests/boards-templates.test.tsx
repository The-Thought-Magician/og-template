import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import Boards from "@/app/boards/page";
import { router } from "./navigation";
import { config, json, open } from "./server";

type Routes = Parameters<typeof open>[1];

const on = () => json({ ...config, boards: true });
const none = () => new Response(null, { status: 204 });
const refused = (status: number, detail: string) => () => json({ detail }, status);

const crew = { id: "t1", name: "Crew", role: "owner", pro: false };
const band = { id: "t2", name: "Band", role: "member", pro: true };
const viewed = { id: "t3", name: "Choir", role: "viewer", pro: true };
const plan = { id: "b1", title: "Plan", colour: "blue", archived: false };

const ours = { key: "weekly", title: "Weekly plan", about: "A plan for each week." };
const event = { key: "event", title: "Event", about: "Plan a day out." };
const gig = { id: "tp1", title: "Gig template", colour: "pink", archived: false };
const old = { id: "tp2", title: "Old template", colour: "grey", archived: true };
const templates = { ours: [ours, event], team: [gig, old] };

const info = (team: object) => json({ ...team, limits: null, people: [], invites: [] });

/** The overview with Crew, an owner's team, as the only team unless the routes add or replace others. */
function overview(routes: Routes = {}) {
  return open(<Boards />, {
    "GET /api/config": on,
    "GET /api/teams": () => json([crew]),
    "GET /api/teams/t1": () => info(crew),
    "GET /api/teams/t1/boards": () => json([plan]),
    "GET /api/teams/t1/templates": () => json(templates),
    ...routes,
  });
}

/** A team with the given role, as the only team on the overview. */
const alone = (team: object, id: string) => ({
  "GET /api/teams": () => json([team]),
  [`GET /api/teams/${id}`]: () => info(team),
  [`GET /api/teams/${id}/boards`]: () => json([plan]),
  [`GET /api/teams/${id}/templates`]: () => json(templates),
});

/** A team's section once its boards are read, so that its parts are there. */
const region = async (name: string) => {
  const area = within(await screen.findByRole("region", { name }));
  await area.findByRole("link", { name: "Plan" });
  return area;
};
// The form for a new board is in a panel that opens from "New board".
const making = async (name: string) => {
  const area = await region(name);
  await userEvent.click(area.getByRole("button", { name: "New board" }));
  return within(await screen.findByRole("dialog", { name: `New board in ${name}` }));
};
const sent = (calls: ReturnType<typeof open>, route: string) => calls.filter((call) => call.route === route);

test("offers three empty lists, our templates or the team's own to start from", async () => {
  overview();
  const choice = (await making("Crew")).getByRole("combobox", { name: "Start from" });
  expect(within(choice).getAllByRole("option").map((option) => option.textContent)).toEqual([
    "Three empty lists",
    "Weekly plan",
    "Event",
    "Gig template",
  ]);
});

test("leaves out the team group when every template of the team is archived", async () => {
  overview({ "GET /api/teams/t1/templates": () => json({ ours: [ours, event], team: [old] }) });
  const choice = (await making("Crew")).getByRole("combobox", { name: "Start from" });
  expect(within(choice).queryByRole("group", { name: "Your team" })).toBeNull();
  expect(within(choice).queryByRole("option", { name: "Old template" })).toBeNull();
});

test("shows what the chosen template of ours is about", async () => {
  overview();
  const choice = (await making("Crew")).getByRole("combobox", { name: "Start from" });
  await userEvent.selectOptions(choice, "weekly");
  expect(screen.getByText("A plan for each week.")).toBeInTheDocument();
  await userEvent.selectOptions(choice, "");
  expect(screen.queryByText("A plan for each week.")).toBeNull();
});

test("makes the board from the chosen template and opens it", async () => {
  const calls = overview({ "POST /api/teams/t1/boards": () => json({ id: "b9", title: "New", colour: "blue", archived: false }, 201) });
  const area = await making("Crew");
  await userEvent.type(area.getByRole("textbox", { name: "Board name" }), "New");
  await userEvent.selectOptions(area.getByRole("combobox", { name: "Start from" }), "weekly");
  await userEvent.click(area.getByRole("button", { name: "Make the board" }));
  expect(sent(calls, "POST /api/teams/t1/boards")[0].body).toEqual({ title: "New", colour: "blue", template: "weekly" });
  expect(router.push).toHaveBeenCalledWith("/boards/b9");
});

test("makes an empty board, with no template sent, when none is chosen", async () => {
  const calls = overview({ "POST /api/teams/t1/boards": () => json({ id: "b9", title: "New", colour: "blue", archived: false }, 201) });
  const area = await making("Crew");
  await userEvent.type(area.getByRole("textbox", { name: "Board name" }), "New");
  await userEvent.click(area.getByRole("button", { name: "Make the board" }));
  const body = sent(calls, "POST /api/teams/t1/boards")[0].body as object;
  expect(body).toEqual({ title: "New", colour: "blue" });
  expect(body).not.toHaveProperty("template");
});

test("lists the team's templates as links that open as boards; archived ones say so", async () => {
  overview();
  const area = await region("Crew");
  expect(area.getByRole("link", { name: "Gig template" })).toHaveAttribute("href", "/boards/tp1");
  expect(area.getByText("Archived")).toBeInTheDocument();
});

test("says when the team has no templates of its own", async () => {
  overview({ "GET /api/teams/t1/templates": () => json({ ours: [ours, event], team: [] }) });
  expect(await (await region("Crew")).findByText("No templates yet.")).toBeInTheDocument();
});

test("an owner deletes a template after asking, and the list is read again", async () => {
  const calls = overview({
    "DELETE /api/boards/tp1": none,
    "GET /api/teams/t1/templates": [() => json(templates), () => json({ ours: [ours, event], team: [old] })],
  });
  const area = await region("Crew");
  await userEvent.click(await area.findByRole("button", { name: "Delete Gig template" }));
  await userEvent.click(area.getByRole("button", { name: "Yes, delete" }));
  expect(sent(calls, "DELETE /api/boards/tp1")).toHaveLength(1);
  expect(await screen.findByRole("status")).toHaveTextContent("Deleted Gig template.");
  expect(area.queryByRole("link", { name: "Gig template" })).toBeNull();
});

test("shows why a template could not be deleted", async () => {
  overview({ "DELETE /api/boards/tp1": refused(409, "This board is not here any more.") });
  const area = await region("Crew");
  await userEvent.click(await area.findByRole("button", { name: "Delete Gig template" }));
  await userEvent.click(area.getByRole("button", { name: "Yes, delete" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("This board is not here any more.");
});

test("a member sees the templates but no delete, and no owner-only control", async () => {
  overview(alone(band, "t2"));
  const area = await region("Band");
  expect(await area.findByRole("link", { name: "Gig template" })).toBeInTheDocument();
  expect(area.queryByRole("button", { name: "Delete Gig template" })).toBeNull();
});

test("a viewer sees the templates and starts nothing, and sees no import", async () => {
  overview(alone(viewed, "t3"));
  const area = await region("Choir");
  expect(await area.findByRole("link", { name: "Gig template" })).toBeInTheDocument();
  expect(area.queryByRole("combobox", { name: "Start from" })).toBeNull();
  expect(area.queryByText("Import from Trello")).toBeNull();
});

test("a failed read of the templates shows the failure in the team", async () => {
  overview({ "GET /api/teams/t1/templates": refused(500, "Something went wrong. Try again.") });
  expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong. Try again.");
});

test("the busy state keeps a second delete from starting", async () => {
  let release!: () => void;
  const waiting = new Promise<Response>((resolve) => {
    release = () => resolve(new Response(null, { status: 204 }));
  });
  overview({ "DELETE /api/boards/tp1": () => waiting });
  const area = await region("Crew");
  await userEvent.click(await area.findByRole("button", { name: "Delete Gig template" }));
  await userEvent.click(area.getByRole("button", { name: "Yes, delete" }));
  expect(area.getByRole("button", { name: "Delete Gig template" })).toBeDisabled();
  await act(async () => release());
});
