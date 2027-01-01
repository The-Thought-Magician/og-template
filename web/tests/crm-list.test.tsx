import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import CrmsPage from "@/app/crm/page";
import { router } from "./navigation";
import { Boundary, config, json, notFoundDigest, open, signedOut } from "./server";

const on = () => json({ ...config, tables: true, crm: true });
const crm = { id: "c1", book_id: "b1", team_id: "t1", title: "Sales", currency: "USD", role: "owner", roles: {}, chances: {}, stale_days: 14 };
const team = { id: "t1", name: "Acme team", role: "member", pro: false };
const teams = () => json([team]);

test("the page is not there while the CRM is off", async () => {
  open(
    <Boundary>
      <CrmsPage />
    </Boundary>,
    { "GET /api/config": () => json(config) },
  );
  expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
});

test("a visitor who is not signed in is sent to log in", async () => {
  open(<CrmsPage />, { "GET /api/config": on, "GET /api/auth/me": signedOut });
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/login"));
});

test("a person with no team is sent to make one", async () => {
  open(<CrmsPage />, { "GET /api/config": on, "GET /api/teams": () => json([]) });
  expect(await screen.findByRole("link", { name: "Make a team" })).toHaveAttribute("href", "/teams");
});

test("the list shows why teams did not load", async () => {
  open(<CrmsPage />, { "GET /api/config": on, "GET /api/teams": () => json({ detail: "Something went wrong. Try again." }, 500) });
  expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong.");
});

test("each team's CRMs are listed with a link to each", async () => {
  open(<CrmsPage />, { "GET /api/config": on, "GET /api/teams": teams, "GET /api/teams/t1/crm": () => json([crm]) });
  expect(await screen.findByRole("link", { name: /Sales/ })).toHaveAttribute("href", "/crm/c1");
  expect(screen.getByRole("region", { name: "Acme team" })).toHaveTextContent("USD");
});

test("a team with no CRM says so", async () => {
  open(<CrmsPage />, { "GET /api/config": on, "GET /api/teams": teams, "GET /api/teams/t1/crm": () => json([]) });
  expect(await screen.findByText(/No CRM yet. Use New CRM to start./)).toBeInTheDocument();
});

test("a viewer is told to ask a member, and sees no form", async () => {
  const viewer = { ...team, role: "viewer" };
  open(<CrmsPage />, { "GET /api/config": on, "GET /api/teams": () => json([viewer]), "GET /api/teams/t1/crm": () => json([]) });
  expect(await screen.findByText(/Ask a member to make one./)).toBeInTheDocument();
  expect(screen.queryByRole("form", { name: "Make a CRM in Acme team" })).toBeNull();
  expect(screen.queryByRole("button", { name: "New CRM" })).toBeNull();
});

test("a failure of one team's CRMs stays in that team", async () => {
  const other = { id: "t2", name: "Other team", role: "member", pro: false };
  open(<CrmsPage />, {
    "GET /api/config": on,
    "GET /api/teams": () => json([team, other]),
    "GET /api/teams/t1/crm": () => json({ detail: "Team not found." }, 404),
    "GET /api/teams/t2/crm": () => json([]),
  });
  const failed = await screen.findByRole("alert");
  expect(within(failed.closest("section")!).getByRole("heading", { name: "Acme team" })).toBeInTheDocument();
  expect(failed).toHaveTextContent("Team not found.");
  expect(screen.getByText(/No CRM yet/)).toBeInTheDocument();
});

test("a new CRM takes a name and a currency, and opens", async () => {
  const user = userEvent.setup();
  const calls = open(<CrmsPage />, {
    "GET /api/config": on,
    "GET /api/teams": teams,
    "GET /api/teams/t1/crm": () => json([]),
    "POST /api/teams/t1/crm": () => json(crm, 201),
  });
  await user.click(await screen.findByRole("button", { name: "New CRM" }));
  const form = screen.getByRole("form", { name: "Make a CRM in Acme team" });
  await user.type(within(form).getByRole("textbox", { name: /CRM name/ }), " Sales ");
  await user.type(within(form).getByRole("textbox", { name: /Currency/ }), "usd");
  await user.click(within(form).getByRole("button", { name: "Make the CRM" }));
  await waitFor(() => expect(router.push).toHaveBeenCalledWith("/crm/c1"));
  expect(calls.at(-1)?.body).toEqual({ title: "Sales", currency: "USD" });
});

test("a currency that is not three capitals is refused before it is sent", async () => {
  const user = userEvent.setup();
  const calls = open(<CrmsPage />, { "GET /api/config": on, "GET /api/teams": teams, "GET /api/teams/t1/crm": () => json([]) });
  await user.click(await screen.findByRole("button", { name: "New CRM" }));
  const form = screen.getByRole("form", { name: "Make a CRM in Acme team" });
  await user.type(within(form).getByRole("textbox", { name: /CRM name/ }), "Sales");
  await user.type(within(form).getByRole("textbox", { name: /Currency/ }), "US");
  await user.click(within(form).getByRole("button", { name: "Make the CRM" }));
  expect(within(form).getByRole("alert")).toHaveTextContent("Use three capital letters");
  expect(calls.some((call) => call.route.startsWith("POST"))).toBe(false);
});

test("a refused CRM keeps what was typed and says why", async () => {
  const user = userEvent.setup();
  open(<CrmsPage />, {
    "GET /api/config": on,
    "GET /api/teams": teams,
    "GET /api/teams/t1/crm": () => json([]),
    "POST /api/teams/t1/crm": () => json({ detail: "A team holds 100 CRMs." }, 409),
  });
  await user.click(await screen.findByRole("button", { name: "New CRM" }));
  const form = screen.getByRole("form", { name: "Make a CRM in Acme team" });
  await user.type(within(form).getByRole("textbox", { name: /CRM name/ }), "Sales");
  await user.type(within(form).getByRole("textbox", { name: /Currency/ }), "EUR");
  await user.click(within(form).getByRole("button", { name: "Make the CRM" }));
  expect(await within(form).findByRole("alert")).toHaveTextContent("A team holds 100 CRMs.");
  expect(within(form).getByRole("textbox", { name: /CRM name/ })).toHaveValue("Sales");
  expect(within(form).getByRole("button", { name: "Make the CRM" })).toBeEnabled();
});

test("the New CRM panel closes with Close, and the form is not kept", async () => {
  const user = userEvent.setup();
  open(<CrmsPage />, { "GET /api/config": on, "GET /api/teams": teams, "GET /api/teams/t1/crm": () => json([]) });
  await user.click(await screen.findByRole("button", { name: "New CRM" }));
  expect(screen.getByRole("form", { name: "Make a CRM in Acme team" })).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.queryByRole("form", { name: "Make a CRM in Acme team" })).toBeNull();
});
