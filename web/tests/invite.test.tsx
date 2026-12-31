import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { StrictMode } from "react";
import { beforeEach, expect, test } from "vitest";
import Invite from "@/app/invite/page";
import Login from "@/app/login/page";
import Home from "@/app/page";
import Signup from "@/app/signup/page";
import { router } from "./navigation";
import { Boundary, config, json, notFoundDigest, open, signedOut, user } from "./server";

const on = () => json({ ...config, teams: true });
const team = () => json({ id: "t1", name: "Crew", role: "member", pro: false });
const refused = (status: number, detail: string) => () => json({ detail }, status);

const visit = (routes: Parameters<typeof open>[1] = {}) => open(<Invite />, { "GET /api/config": on, ...routes });
const join = async () => userEvent.click(await screen.findByRole("button", { name: "Join the team" }));

beforeEach(() => {
  sessionStorage.clear();
  window.history.replaceState(null, "", "/invite");
});

test("is not there while teams are off", async () => {
  open(
    <Boundary>
      <Invite />
    </Boundary>,
  );
  expect(await screen.findByText(notFoundDigest)).toBeInTheDocument();
});

test("takes the token from the fragment, keeps it and asks a visitor to sign in", async () => {
  window.history.replaceState(null, "", "/invite#token=abc");
  const calls = visit({ "GET /api/auth/me": signedOut });
  expect(await screen.findByRole("link", { name: "Log in" })).toHaveAttribute("href", "/login");
  expect(screen.getByRole("link", { name: "Sign up" })).toHaveAttribute("href", "/signup");
  await waitFor(() => expect(window.location.hash).toBe(""));
  await waitFor(() => expect(sessionStorage.getItem("invite")).toBe("abc"));
  expect(router.replace).not.toHaveBeenCalled();
  expect(calls.map((call) => call.route).filter((route) => route.startsWith("POST"))).toEqual([]);
  expect(document.title).toBe("Join a team · Acme");
});

test("joins with the token when React runs its effects twice, then forgets it", async () => {
  window.history.replaceState(null, "", "/invite#token=abc");
  const calls = open(
    <StrictMode>
      <Invite />
    </StrictMode>,
    { "GET /api/config": on, "POST /api/teams/invites/accept": team },
  );
  await join();
  await waitFor(() => expect(router.push).toHaveBeenCalledWith("/teams/t1"));
  expect(calls.at(-1)).toMatchObject({ route: "POST /api/teams/invites/accept", body: { token: "abc" } });
  expect(sessionStorage.getItem("invite")).toBeNull();
});

test("a newer link replaces the kept one", async () => {
  sessionStorage.setItem("invite", "old");
  window.history.replaceState(null, "", "/invite#token=new");
  visit({ "GET /api/auth/me": signedOut });
  await screen.findByRole("link", { name: "Log in" });
  await waitFor(() => expect(sessionStorage.getItem("invite")).toBe("new"));
});

test("without a token it says that the link is not complete", async () => {
  visit();
  expect(await screen.findByText(/This link is not complete/)).toHaveTextContent("Ask a team owner for a new one.");
  expect(screen.queryByRole("button")).toBeNull();
});

test.each([
  [400, "That invite has been used or has expired.", "Ask a team owner for a new link."],
  [403, "Sign in with the email address that was invited.", "Sign out on the account page, then open the link again."],
  [409, "A free team holds 10 people.", "Ask a team owner to make room, then open the link again."],
])("a %i refusal is explained and the token forgotten", async (status, detail, next) => {
  sessionStorage.setItem("invite", "abc");
  visit({ "POST /api/teams/invites/accept": refused(status, detail) });
  await join();
  expect(await screen.findByRole("alert")).toHaveTextContent(detail);
  expect(screen.getByText(next)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Join the team" })).toBeNull();
  expect(sessionStorage.getItem("invite")).toBeNull();
});

test("a server failure keeps the token for another try", async () => {
  sessionStorage.setItem("invite", "abc");
  visit({ "POST /api/teams/invites/accept": [refused(500, "Something went wrong. Try again."), team] });
  await join();
  expect(await screen.findByRole("alert")).toHaveTextContent("Something went wrong.");
  expect(sessionStorage.getItem("invite")).toBe("abc");
  await join();
  await waitFor(() => expect(router.push).toHaveBeenCalledWith("/teams/t1"));
});

test("an ended session asks to sign in again and keeps the token", async () => {
  sessionStorage.setItem("invite", "abc");
  visit({ "POST /api/teams/invites/accept": signedOut });
  await join();
  expect(await screen.findByRole("link", { name: "Log in" })).toBeInTheDocument();
  expect(sessionStorage.getItem("invite")).toBe("abc");
});

test.each([
  [Login, "login", "Log in"],
  [Signup, "signup", "Create account"],
])("after %o by password a pending invite leads to it", async (Page, mode, button) => {
  sessionStorage.setItem("invite", "abc");
  open(<Page />, { "GET /api/config": on, "GET /api/auth/me": signedOut, [`POST /api/auth/${mode}`]: () => json(user) });
  await userEvent.type(await screen.findByLabelText("Email"), "ada@example.com");
  await userEvent.type(screen.getByLabelText("Password"), "a long password");
  await userEvent.click(screen.getByRole("button", { name: button }));
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/invite"));
  expect(router.replace).not.toHaveBeenCalledWith("/");
});

test("after a provider sign-in, which lands on the home page, a pending invite leads to it", async () => {
  sessionStorage.setItem("invite", "abc");
  open(<Home />, { "GET /api/config": on });
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/invite"));
  expect(router.replace).toHaveBeenCalledTimes(1);
});

test.each([
  ["signed in", () => json(user)],
  ["signed out", signedOut],
])("Not now forgets the link and goes home when %s", async (_, me) => {
  window.history.replaceState(null, "", "/invite#token=abc");
  const calls = visit({ "GET /api/auth/me": me });
  await userEvent.click(await screen.findByRole("button", { name: "Not now" }));
  expect(sessionStorage.getItem("invite")).toBeNull();
  expect(router.push).toHaveBeenCalledWith("/");
  expect(calls.filter((call) => call.route.startsWith("POST"))).toEqual([]);
});

test("a kept token is ignored while teams are off", async () => {
  sessionStorage.setItem("invite", "abc");
  open(<Home />);
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/insights"));
});
