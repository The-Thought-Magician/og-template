import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test } from "vitest";
import { Google } from "@/components/assistant/google";
import { router, url } from "./navigation";
import { json, open } from "./server";

const mail = { service: "mail", connected: false, gone: false };
const calendar = { service: "calendar", connected: false, gone: false };
const grants = (body: object) => () => json(body);
const listed = { ready: true, grants: [mail, calendar] };

beforeEach(() => {
  router.replace.mockClear();
});

afterEach(() => {
  url.search = "";
});

test("says what each connection lets the assistant do, and offers to connect", async () => {
  open(<Google />, { "GET /api/assistant/google": grants(listed) });
  const [mailRow, calendarRow] = await screen.findAllByRole("listitem");
  expect(within(mailRow).getByRole("heading", { name: "Mail" })).toBeInTheDocument();
  expect(within(mailRow).getByText(/read and search your mail/)).toBeInTheDocument();
  expect(within(mailRow).getByText(/It sends or trashes mail only after you approve/)).toBeInTheDocument();
  expect(within(mailRow).getByText("Not connected.")).toBeInTheDocument();
  expect(within(mailRow).getByRole("link", { name: "Connect" })).toHaveAttribute("href", "/api/assistant/google/start?service=mail");
  expect(within(calendarRow).getByRole("link", { name: "Connect" })).toHaveAttribute("href", "/api/assistant/google/start?service=calendar");
  expect(within(calendarRow).getByText(/guests, and deletes, happen only after you approve/)).toBeInTheDocument();
});

test("says when Google is not set up, and offers no connect link", async () => {
  open(<Google />, { "GET /api/assistant/google": grants({ ready: false, grants: [mail, calendar] }) });
  expect(await screen.findByText(/Google is not set up on this server/)).toBeInTheDocument();
  expect(screen.queryByRole("link", { name: "Connect" })).not.toBeInTheDocument();
});

test("shows a connection as connected, and offers connect again when Google refused it", async () => {
  const gone = { service: "calendar", connected: true, gone: true };
  open(<Google />, { "GET /api/assistant/google": grants({ ready: true, grants: [{ ...mail, connected: true }, gone] }) });
  const [mailRow, calendarRow] = await screen.findAllByRole("listitem");
  expect(within(mailRow).getByText("Connected.")).toBeInTheDocument();
  expect(within(mailRow).queryByRole("link")).not.toBeInTheDocument();
  expect(within(mailRow).getByRole("button", { name: "Disconnect mail" })).toBeInTheDocument();
  expect(within(calendarRow).getByText("Google no longer accepts this connection. Connect again.")).toBeInTheDocument();
  expect(within(calendarRow).getByRole("link", { name: "Connect again" })).toHaveAttribute("href", "/api/assistant/google/start?service=calendar");
});

test("disconnects only after a second press, then shows it as not connected", async () => {
  const calls = open(<Google />, {
    "GET /api/assistant/google": grants({ ready: true, grants: [{ ...mail, connected: true }, calendar] }),
    "DELETE /api/assistant/google/mail": () => json(mail),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Disconnect mail" }));
  expect(screen.getByText(/Disconnect mail\? The assistant stops using it/)).toBeInTheDocument();
  expect(calls.some((call) => call.route.startsWith("DELETE"))).toBe(false);
  await userEvent.click(screen.getByRole("button", { name: "Yes, disconnect" }));
  await waitFor(() => expect(within(screen.getAllByRole("listitem")[0]).getByText("Not connected.")).toBeInTheDocument());
  expect(calls.filter((call) => call.route.startsWith("DELETE"))).toHaveLength(1);
  expect(within(screen.getAllByRole("listitem")[0]).getByRole("link", { name: "Connect" })).toHaveAttribute("href", "/api/assistant/google/start?service=mail");
  expect(screen.getByRole("heading", { name: "Google" })).toHaveFocus();
});

test("keeps the connection when the owner keeps it", async () => {
  const calls = open(<Google />, { "GET /api/assistant/google": grants({ ready: true, grants: [{ ...mail, connected: true }, calendar] }) });
  await userEvent.click(await screen.findByRole("button", { name: "Disconnect mail" }));
  await userEvent.click(screen.getByRole("button", { name: "Keep it connected" }));
  expect(screen.getByRole("button", { name: "Disconnect mail" })).toBeInTheDocument();
  expect(calls.some((call) => call.route.startsWith("DELETE"))).toBe(false);
});

test("turns the disconnect button off while the call runs", async () => {
  let finish = () => {};
  open(<Google />, {
    "GET /api/assistant/google": grants({ ready: true, grants: [{ ...mail, connected: true }, calendar] }),
    "DELETE /api/assistant/google/mail": () =>
      new Promise<Response>((resolve) => {
        finish = () => resolve(json(mail));
      }),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Disconnect mail" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, disconnect" }));
  expect(screen.getByRole("button", { name: "Disconnect mail" })).toBeDisabled();
  finish();
  await waitFor(() => expect(within(screen.getAllByRole("listitem")[0]).getByText("Not connected.")).toBeInTheDocument());
});

test("says why the connections could not load", async () => {
  open(<Google />, { "GET /api/assistant/google": () => json({ detail: "Google is down." }, 503) });
  expect(await screen.findByRole("alert")).toHaveTextContent("Google is down.");
  expect(screen.queryByText("Loading")).not.toBeInTheDocument();
});

test("says why a disconnect failed, and keeps the connection", async () => {
  open(<Google />, {
    "GET /api/assistant/google": grants({ ready: true, grants: [{ ...mail, connected: true }, calendar] }),
    "DELETE /api/assistant/google/mail": () => json({ detail: "Try again in a minute." }, 409),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Disconnect mail" }));
  await userEvent.click(screen.getByRole("button", { name: "Yes, disconnect" }));
  expect(await screen.findByRole("alert")).toHaveTextContent("Try again in a minute.");
  expect(screen.getByText("Connected.")).toBeInTheDocument();
});

test("shows the sentence for the result Google sent back, and cleans the address", async () => {
  url.search = "google=mail-connected";
  open(<Google />, { "GET /api/assistant/google": grants(listed) });
  await screen.findAllByRole("listitem");
  expect(screen.getByRole("status")).toHaveTextContent("Mail is connected.");
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/assistant?show=google"));
});

test("a result that says a box was not ticked is an alert", async () => {
  url.search = "google=calendar-not-ticked";
  open(<Google />, { "GET /api/assistant/google": grants(listed) });
  expect(await screen.findByRole("alert")).toHaveTextContent(/Tick the calendar access on Google's page/);
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/assistant?show=google"));
});

test("leaves the address alone when there is no result", async () => {
  open(<Google />, { "GET /api/assistant/google": grants(listed) });
  await screen.findAllByRole("listitem");
  expect(router.replace).not.toHaveBeenCalled();
  expect(screen.queryByRole("status")).not.toBeInTheDocument();
});

test("cleans the address of a result it does not know, and shows no sentence for it", async () => {
  url.search = "google=something-new";
  open(<Google />, { "GET /api/assistant/google": grants(listed) });
  await screen.findAllByRole("listitem");
  await waitFor(() => expect(router.replace).toHaveBeenCalledWith("/assistant?show=google"));
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});
