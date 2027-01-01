import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import TeamPage from "@/app/teams/[id]/page";
import Teams from "@/app/teams/page";
import { Header } from "@/components/header";
import { router, url } from "./navigation";
import { Boundary, config, json, notFoundDigest, open, signedOut } from "./server";

const on = () => json({ ...config, teams: true });
const empty = () => new Response(null, { status: 204 });
const refused = (status: number, detail: string) => () => json({ detail }, status);

const ada = { user_id: "u1", name: null, email: "ada@example.com", role: "owner" };
const bob = { user_id: "u2", name: "Bob B", email: "bob@example.com", role: "member" };
const waiting = { id: "v1", email: "cyd@example.com", role: "viewer", expires_at: "2026-05-08T10:00:00Z" };
const crew = { id: "i1", name: "Crew", role: "owner", pro: false, limits: { people: 10, boards: 10 }, people: [ada, bob], invites: [waiting] };
const shown = (changes: object = {}) => () => json({ ...crew, ...changes });

type Routes = Parameters<typeof open>[1];
const list = (routes: Routes = {}) => open(<Teams />, { "GET /api/config": on, ...routes });
const team = (routes: Routes = {}) => open(<TeamPage />, { "GET /api/config": on, "GET /api/teams/i1": shown(), ...routes });
const click = async (name: string | RegExp) => userEvent.click(await screen.findByRole("button", { name }));
const sent = (calls: ReturnType<typeof open>) => calls.filter((call) => !call.route.startsWith("GET"));
// Bob's row is a button for an owner; it opens his details in a panel.
const openBob = () => click(/Bob B/);

test.each([
  [Teams, "teams"],
  [TeamPage, "team"],
])("%o is not there while teams are off", async (Page) => {
  open(
    <Boundary>
      <Page />
    </Boundary>,
  );
  expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
});

test.each([Teams, TeamPage])("%o sends a signed out visitor to log in", async (Page) => {
  open(<Page />, { "GET /api/config": on, "GET /api/auth/me": signedOut });
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
});

test.each([
  [false, false, ["Acme", "Insights", "Account"]],
  [true, false, ["Acme", "Insights", "Teams", "Account"]],
  [true, true, ["Acme", "Insights", "Boards", "Teams", "Account"]],
])("with teams %s and boards %s the header links are right", async (teams, boards, names) => {
  open(<Header />, { "GET /api/config": () => json({ ...config, teams, boards }) });
  await screen.findByRole("link", { name: "Acme" });
  expect(screen.getAllByRole("link").map((link) => link.textContent)).toEqual(names);
});

test("lists the teams with the role and plan", async () => {
  list({
    "GET /api/teams": () =>
      json([
        { id: "t1", name: "Crew", role: "owner", pro: false },
        { id: "t2", name: "Band", role: "viewer", pro: true },
      ]),
  });
  expect(screen.queryByRole("link", { name: /Crew/ })).toBeNull();
  expect(await screen.findByRole("link", { name: /Crew/ })).toHaveAttribute("href", "/teams/t1");
  const [first, second] = screen.getAllByRole("listitem");
  expect(first).toHaveTextContent("Owner");
  expect(second).toHaveTextContent("Viewer");
  expect(second).toHaveTextContent("Pro");
  expect(document.title).toBe("Teams · Acme");
});

test("filters the teams by name, whatever the capitals, and says when none has the name", async () => {
  list({
    "GET /api/teams": () =>
      json([
        { id: "t1", name: "Crew", role: "owner", pro: false },
        { id: "t2", name: "Band", role: "viewer", pro: true },
      ]),
  });
  const search = await screen.findByLabelText("Search teams");
  await userEvent.type(search, "  cRe ");
  expect(screen.getByRole("link", { name: /Crew/ })).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: /Band/ })).toBeNull();
  await userEvent.clear(search);
  await userEvent.type(search, "zzz");
  expect(screen.getByText("No team has that name.")).toBeInTheDocument();
  expect(screen.queryByRole("link")).toBeNull();
});

test("says when there is no team, then makes one in a panel and opens it", async () => {
  const calls = list({
    "GET /api/teams": () => json([]),
    "POST /api/teams": [refused(422, "name: Use a name made of ordinary characters."), () => json({ id: "t1" }, 201)],
  });
  expect(await screen.findByText("No teams yet. Make one to work with others.")).toBeInTheDocument();
  expect(screen.queryByLabelText("Team name")).toBeNull();
  await click("New team");
  // The name box takes focus when the panel opens, not the close button.
  expect(screen.getByLabelText("Team name")).toHaveFocus();
  await userEvent.type(screen.getByLabelText("Team name"), "Crew");
  await click("Make the team");
  expect(await screen.findByRole("alert")).toHaveTextContent("Use a name made of ordinary characters.");
  await click("Make the team");
  await waitFor(() => expect(router.push).toHaveBeenCalledWith("/teams/t1"));
  expect(sent(calls).at(-1)).toMatchObject({ body: { name: "Crew" } });
});

test("shows why the teams did not load", async () => {
  list({ "GET /api/teams": refused(500, "Something went wrong. Try again.") });
  expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong.");
  expect(screen.queryByText("Loading")).toBeNull();
});

test("a team that is not yours is not found", async () => {
  open(
    <Boundary>
      <TeamPage />
    </Boundary>,
    { "GET /api/config": on, "GET /api/teams/i1": refused(404, "That team does not exist.") },
  );
  expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
});

test("shows loading, then why the team did not load", async () => {
  team({ "GET /api/teams/i1": refused(500, "Something went wrong. Try again.") });
  expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong.");
  expect(screen.queryByRole("status", { name: "Loading" })).toBeNull();
});

test("an owner sees people and open invites, and the reader is marked", async () => {
  team();
  expect(await screen.findByRole("heading", { level: 1, name: "Crew" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "People" })).toHaveAttribute("aria-current", "page");
  expect(screen.getByText("3 of 10 places used on the free plan.")).toBeInTheDocument();
  expect(screen.getByText("Bob B")).toBeInTheDocument();
  expect(screen.getByText("bob@example.com")).toBeInTheDocument();
  expect(screen.getByText("You").closest("li")).toHaveTextContent("ada@example.com");
  expect(screen.getByText("cyd@example.com").closest("li")).toHaveTextContent("Viewer");
  expect(screen.getByRole("button", { name: "Invite someone" })).toBeInTheDocument();
  await openBob();
  expect(screen.getByLabelText("Role of Bob B")).toHaveValue("member");
  // Leaving is how an owner removes themselves.
  expect(screen.queryByRole("button", { name: "Remove ada@example.com" })).toBeNull();
});

test.each(["member", "viewer"])("a %s reads the people and cannot change them", async (role) => {
  const calls = team({ "GET /api/teams/i1": shown({ role, invites: [] }) });
  expect(await screen.findByText("A free team holds 10 people.")).toBeInTheDocument();
  expect(screen.queryByRole("textbox")).toBeNull();
  expect(screen.queryByRole("combobox")).toBeNull();
  expect(screen.getByText("bob@example.com").closest("li")).toHaveTextContent("Member");
  expect(screen.queryByRole("button", { name: /Bob B/ })).toBeNull();
  expect(screen.queryByRole("button", { name: "Invite someone" })).toBeNull();
  expect(screen.queryByRole("heading", { name: "Invites" })).toBeNull();
  expect(sent(calls)).toEqual([]);
});

test.each(["member", "viewer"])("a %s can only read the settings and leave", async (role) => {
  url.search = "show=settings";
  const calls = team({ "GET /api/teams/i1": shown({ role, invites: [] }), "DELETE /api/teams/i1/people/u1": empty });
  expect(await screen.findByRole("link", { name: "Settings" })).toHaveAttribute("aria-current", "page");
  expect(screen.queryByLabelText("Team name")).toBeNull();
  expect(screen.queryByRole("button", { name: "Invite someone" })).toBeNull();
  await click("Leave the team");
  await click("Stay");
  expect(sent(calls)).toEqual([]);
  await click("Leave the team");
  await click("Yes, leave");
  await waitFor(() => expect(router.push).toHaveBeenCalledWith("/teams"));
});

test("a pro team has no limit to show", async () => {
  team({ "GET /api/teams/i1": shown({ pro: true, limits: null }) });
  await screen.findByRole("heading", { level: 2, name: "People" });
  expect(screen.queryByText(/free/)).toBeNull();
});

test("the last owner is told why they cannot leave", async () => {
  url.search = "show=settings";
  team({ "DELETE /api/teams/i1/people/u1": refused(409, "A team needs an owner.") });
  await click("Leave the team");
  await click("Yes, leave");
  expect(await screen.findByRole("alert")).toHaveTextContent("A team needs an owner.");
  expect(router.push).not.toHaveBeenCalled();
});

test("renames the team", async () => {
  url.search = "show=settings";
  const calls = team({
    "GET /api/teams/i1": [shown(), shown({ name: "Band" })],
    "POST /api/teams/i1": empty,
  });
  const name = await screen.findByLabelText("Team name");
  await userEvent.clear(name);
  await userEvent.type(name, "Band");
  await click("Save the name");
  expect(await screen.findByRole("heading", { level: 1, name: "Band" })).toBeInTheDocument();
  expect(screen.getByRole("status")).toHaveTextContent("Saved the name.");
  expect(sent(calls)[0]).toMatchObject({ body: { name: "Band" } });
});

test("changes a role in the person's panel", async () => {
  const calls = team({ "POST /api/teams/i1/people/u2": empty });
  await openBob();
  const role = await screen.findByLabelText("Role of Bob B");
  expect(screen.getByRole("button", { name: "Save role of Bob B" })).toBeDisabled();
  await userEvent.selectOptions(role, "viewer");
  await click("Save role of Bob B");
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Saved the role of Bob B."));
  expect(sent(calls)[0]).toMatchObject({ body: { role: "viewer" } });
});

test("closing a person's panel returns focus to their row", async () => {
  team();
  await openBob();
  await click("Close");
  await waitFor(() => expect(screen.getByRole("button", { name: /Bob B/ })).toHaveFocus());
  expect(screen.queryByLabelText("Role of Bob B")).toBeNull();
});

test("removes a person after asking, and moves focus to the list", async () => {
  const calls = team({
    "GET /api/teams/i1": [shown(), shown({ people: [ada] })],
    "DELETE /api/teams/i1/people/u2": empty,
  });
  await openBob();
  await click("Remove Bob B");
  expect(screen.getByRole("group", { name: "Remove Bob B from the team?" })).toBeInTheDocument();
  await click("Keep them");
  expect(screen.getByRole("button", { name: "Remove Bob B" })).toHaveFocus();
  expect(sent(calls)).toEqual([]);
  await click("Remove Bob B");
  await click("Yes, remove");
  await waitFor(() => expect(screen.queryByText("Bob B")).toBeNull());
  await waitFor(() => expect(screen.getByRole("heading", { name: "People" })).toHaveFocus());
});

test("a removal that fails says why and returns to its button", async () => {
  team({ "DELETE /api/teams/i1/people/u2": refused(500, "Something went wrong. Try again.") });
  await openBob();
  await click("Remove Bob B");
  await click("Yes, remove");
  expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong.");
  await waitFor(() => expect(screen.getByRole("button", { name: "Remove Bob B" })).toHaveFocus());
});

test("an invite that cannot be removed stays, with the reason", async () => {
  team({ "DELETE /api/teams/i1/invites/v1": refused(500, "Something went wrong. Try again.") });
  await click("Remove the invite for cyd@example.com");
  expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong.");
  expect(screen.getByText("cyd@example.com")).toBeInTheDocument();
  expect(screen.getByRole("heading", { name: "Invites" })).not.toHaveFocus();
});

test("a role changed elsewhere shows after the next read", async () => {
  team({
    "GET /api/teams/i1": [shown(), shown({ people: [ada, { ...bob, role: "viewer" }] })],
    "DELETE /api/teams/i1/invites/v1": empty,
  });
  await click("Remove the invite for cyd@example.com");
  await waitFor(() => expect(screen.getByText("bob@example.com").closest("li")).toHaveTextContent("Viewer"));
  await openBob();
  expect(screen.getByLabelText("Role of Bob B")).toHaveValue("viewer");
  expect(screen.getByRole("button", { name: "Save role of Bob B" })).toBeDisabled();
});

test("invites by email in a panel, shows the link once and copies it", async () => {
  const link = "http://localhost:3000/invite#token=abc";
  const calls = team({
    "GET /api/teams/i1": [shown({ invites: [] }), shown()],
    "POST /api/teams/i1/invites": () => json({ link, emailed: true }, 201),
  });
  expect(await screen.findByText("No open invites.")).toBeInTheDocument();
  await click("Invite someone");
  await userEvent.type(screen.getByLabelText("Email"), "cyd@example.com");
  await userEvent.selectOptions(screen.getByLabelText("Role"), "viewer");
  const person = userEvent.setup();
  const write = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValueOnce().mockRejectedValueOnce(new Error("no"));
  await click("Make an invite link");
  expect(await screen.findByLabelText("Invite link")).toHaveValue(link);
  expect(screen.getByText("We emailed the link to cyd@example.com.")).toBeInTheDocument();
  const box = screen.getByLabelText<HTMLInputElement>("Invite link");
  await person.click(box);
  // Selected, so that it can be copied by hand.
  expect([box.selectionStart, box.selectionEnd]).toEqual([0, link.length]);
  expect(screen.getByLabelText("Email")).toHaveValue("");
  expect(sent(calls)[0]).toMatchObject({ body: { email: "cyd@example.com", role: "viewer" } });
  await person.click(screen.getByRole("button", { name: "Copy the link" }));
  expect(write).toHaveBeenCalledWith(link);
  expect(await screen.findByText("Copied.")).toBeInTheDocument();
  await person.click(screen.getByRole("button", { name: "Copy the link" }));
  expect(await screen.findByText("Could not copy. Select the link and copy it yourself.")).toBeInTheDocument();
});

test("says when the link was not emailed, and why an invite failed", async () => {
  team({
    "POST /api/teams/i1/invites": [
      () => json({ link: "http://x/invite#token=a", emailed: false }, 201),
      refused(409, "A free team holds 10 people."),
    ],
  });
  await click("Invite someone");
  await userEvent.type(screen.getByLabelText("Email"), "cyd@example.com");
  await click("Make an invite link");
  expect(await screen.findByText("It was not emailed. Send it to cyd@example.com yourself.")).toBeInTheDocument();
  await userEvent.type(screen.getByLabelText("Email"), "dee@example.com");
  // The answer shows while the team is still being read again, with the button off.
  await waitFor(() => expect(screen.getByRole("button", { name: "Make an invite link" })).toBeEnabled());
  await click("Make an invite link");
  expect(await screen.findByRole("alert")).toHaveTextContent("A free team holds 10 people.");
  expect(screen.queryByLabelText("Invite link")).toBeNull();
  expect(screen.getByLabelText("Email")).toHaveValue("dee@example.com");
});

test("removes an invite", async () => {
  const calls = team({
    "GET /api/teams/i1": [shown(), shown({ invites: [] })],
    "DELETE /api/teams/i1/invites/v1": empty,
  });
  await click("Remove the invite for cyd@example.com");
  expect(await screen.findByText("No open invites.")).toBeInTheDocument();
  await waitFor(() => expect(screen.getByRole("heading", { name: "Invites" })).toHaveFocus());
  expect(sent(calls)).toHaveLength(1);
});

test("deletes the team only after its name is typed", async () => {
  url.id = "i1";
  url.search = "show=settings";
  const calls = team({ "DELETE /api/teams/i1": empty });
  const box = await screen.findByLabelText("Type Crew to delete the team");
  const button = screen.getByRole("button", { name: "Delete the team" });
  await userEvent.type(box, "Cre");
  expect(button).toBeDisabled();
  await userEvent.type(box, "w");
  await userEvent.click(button);
  await waitFor(() => expect(router.push).toHaveBeenCalledWith("/teams"));
  expect(within(document.body).queryByRole("alert")).toBeNull();
  expect(sent(calls)).toHaveLength(1);
});

test("the New team and Invite panels close with their Close button", async () => {
  team();
  await click("Invite someone");
  expect(await screen.findByLabelText("Email")).toBeInTheDocument();
  await click("Close");
  await waitFor(() => expect(screen.queryByLabelText("Email")).toBeNull());
  list({ "GET /api/teams": () => json([]) });
  await click("New team");
  expect(await screen.findByLabelText("Team name")).toBeInTheDocument();
  await click("Close");
  await waitFor(() => expect(screen.queryByLabelText("Team name")).toBeNull());
});

test("an owner switches the AI's reading of rows, and the answer is read again", async () => {
  url.search = "show=settings";
  const calls = team({
    "GET /api/config": () => json({ ...config, teams: true, ai: true, tables: true }),
    "GET /api/ai/usage?team=i1": () => json({ limit: 10, left: 10 }),
    "POST /api/teams/i1/ai-reads-rows": empty,
  });
  await userEvent.click(await screen.findByRole("checkbox", { name: "Let the AI read rows to answer questions" }));
  await waitFor(() => expect(screen.getByRole("status")).toHaveTextContent("Saved the AI setting."));
  expect(sent(calls)[0]).toMatchObject({ route: "POST /api/teams/i1/ai-reads-rows", body: { on: true } });
});

test("an owner opens their own role by their email, and cannot remove themself", async () => {
  team();
  await click(/ada@example\.com/);
  expect(await screen.findByLabelText("Role of ada@example.com")).toHaveValue("owner");
  expect(screen.queryByRole("button", { name: "Remove ada@example.com" })).toBeNull();
});
