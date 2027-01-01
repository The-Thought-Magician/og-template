import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test } from "vitest";
import Account from "@/app/account/page";
import { AiLimit } from "@/components/assistant/ai-limit";
import { config, json, open, user } from "./server";

const stored = { requests_a_day: null, dollars_a_day: null, requests_used_today: 3, dollars_used_today: "0.0123", dollars_allowed_today: "0.50", requests_default: 100, dollars_default: "1" };
const limits = (body: object) => () => json({ ...stored, ...body });
const aiOn = () => json({ ...config, ai: true });
const save = () => userEvent.click(screen.getByRole("button", { name: "Save the limits" }));
const saved = (calls: ReturnType<typeof open>) => calls.filter((call) => call.route === "POST /api/account/ai-limits").map((call) => call.body);

test("the account page shows the daily AI limit when AI is on", async () => {
  open(<Account />, { "GET /api/config": aiOn, "GET /api/account/ai-limits": limits({}) });
  expect(await screen.findByRole("heading", { name: "My daily AI limit" })).toBeInTheDocument();
});

test("the account page has no daily AI limit when AI is off", async () => {
  open(<Account />, { "GET /api/account/ai-limits": limits({}) });
  expect(await screen.findByText("ada@example.com")).toBeInTheDocument();
  expect(screen.queryByRole("heading", { name: "My daily AI limit" })).not.toBeInTheDocument();
});

test("the assistant's owner sees the limit even when AI is off, for the assistant's dollars", async () => {
  open(<Account />, {
    "GET /api/config": () => json({ ...config, ai: false }),
    "GET /api/auth/me": () => json({ ...user, assistant: true }),
    "GET /api/account/ai-limits": limits({}),
  });
  expect(await screen.findByRole("heading", { name: "My daily AI limit" })).toBeInTheDocument();
  expect(await screen.findByLabelText("Dollars a day for the assistant")).toBeInTheDocument();
});

test("shows what is used today, with the dollars for the assistant's owner", async () => {
  open(<AiLimit assistant />, { "GET /api/account/ai-limits": limits({}) });
  expect(await screen.findByText("Used today: 3 requests, and $0.0123 of $0.50 for the assistant.")).toBeInTheDocument();
  expect(screen.getByLabelText("Dollars a day for the assistant")).toHaveValue("");
});

test("shows no dollars to anyone who is not the assistant's owner", async () => {
  open(<AiLimit assistant={false} />, { "GET /api/account/ai-limits": limits({ dollars_a_day: "0.25" }) });
  expect(await screen.findByText("Used today: 3 requests.")).toBeInTheDocument();
  expect(screen.queryByLabelText("Dollars a day for the assistant")).not.toBeInTheDocument();
});

test("saves the requests and the dollars as typed, and shows what the server kept", async () => {
  const calls = open(<AiLimit assistant />, {
    "GET /api/account/ai-limits": limits({}),
    "POST /api/account/ai-limits": limits({ requests_a_day: 20, dollars_a_day: "0.50" }),
  });
  await userEvent.type(await screen.findByLabelText("Requests a day"), "20");
  await userEvent.type(screen.getByLabelText("Dollars a day for the assistant"), "0.50");
  await save();
  expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
  expect(saved(calls)).toEqual([{ requests_a_day: 20, dollars_a_day: "0.50" }]);
  expect(screen.getByLabelText("Requests a day")).toHaveValue("20");
  expect(screen.getByLabelText("Dollars a day for the assistant")).toHaveValue("0.50");
});

test("empty fields save as the default, and 0 is a real limit", async () => {
  const calls = open(<AiLimit assistant />, { "GET /api/account/ai-limits": limits({}), "POST /api/account/ai-limits": limits({ requests_a_day: 0 }) });
  await screen.findByLabelText("Requests a day");
  await userEvent.type(screen.getByLabelText("Requests a day"), "0");
  await save();
  await screen.findByRole("status");
  expect(saved(calls)).toEqual([{ requests_a_day: 0, dollars_a_day: null }]);
});

test("Use the default sends both limits back to their defaults", async () => {
  const calls = open(<AiLimit assistant />, {
    "GET /api/account/ai-limits": limits({ requests_a_day: 9, dollars_a_day: "1.5" }),
    "POST /api/account/ai-limits": limits({}),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Use the default" }));
  await screen.findByRole("status");
  expect(saved(calls)).toEqual([{ requests_a_day: null, dollars_a_day: null }]);
  expect(screen.getByLabelText("Requests a day")).toHaveValue("");
  expect(screen.getByLabelText("Dollars a day for the assistant")).toHaveValue("");
});

test("keeps the dollars of someone who is not the assistant's owner when saving", async () => {
  const calls = open(<AiLimit assistant={false} />, {
    "GET /api/account/ai-limits": limits({ dollars_a_day: "0.25" }),
    "POST /api/account/ai-limits": limits({ requests_a_day: 4, dollars_a_day: "0.25" }),
  });
  await userEvent.type(await screen.findByLabelText("Requests a day"), "4");
  await save();
  await screen.findByRole("status");
  expect(saved(calls)).toEqual([{ requests_a_day: 4, dollars_a_day: "0.25" }]);
});

test("refuses what is not a number, next to its field, and sends nothing", async () => {
  const calls = open(<AiLimit assistant />, { "GET /api/account/ai-limits": limits({}) });
  await userEvent.type(await screen.findByLabelText("Requests a day"), "ten");
  await userEvent.type(screen.getByLabelText("Dollars a day for the assistant"), "1001");
  await save();
  const requests = screen.getByLabelText("Requests a day");
  const dollars = screen.getByLabelText("Dollars a day for the assistant");
  expect(within(requests.parentElement!.parentElement!).getByRole("alert")).toHaveTextContent("Write a whole number from 0 to 100000");
  expect(within(dollars.parentElement!.parentElement!).getByRole("alert")).toHaveTextContent("Write dollars from 0 to 1000");
  expect(requests).toHaveAttribute("aria-invalid", "true");
  expect(requests).toHaveValue("ten");
  expect(dollars).toHaveValue("1001");
  expect(saved(calls)).toEqual([]);
});

test("refuses a number of requests that is too big, and a dollar amount with too many decimals", async () => {
  open(<AiLimit assistant />, { "GET /api/account/ai-limits": limits({}) });
  await userEvent.type(await screen.findByLabelText("Requests a day"), "100001");
  await userEvent.type(screen.getByLabelText("Dollars a day for the assistant"), "1.0000000001");
  await save();
  expect(screen.getAllByRole("alert")).toHaveLength(2);
});

test("the help says what an empty field means, with the real default", async () => {
  open(<AiLimit assistant />, { "GET /api/account/ai-limits": limits({}) });
  expect(await screen.findByText("Empty means the default, 100 a day. 0 means no AI requests today.")).toBeInTheDocument();
  expect(screen.getByText("Empty means the default, $1 a day. 0 means no assistant spending today.")).toBeInTheDocument();
});

test("typing again says nothing is saved and clears the alert of the field typed in", async () => {
  open(<AiLimit assistant />, { "GET /api/account/ai-limits": limits({}), "POST /api/account/ai-limits": limits({ requests_a_day: 5 }) });
  await userEvent.type(await screen.findByLabelText("Requests a day"), "x");
  await save();
  expect(screen.getByRole("alert")).toHaveTextContent("Write a whole number from 0 to 100000");
  await userEvent.clear(screen.getByLabelText("Requests a day"));
  await userEvent.type(screen.getByLabelText("Requests a day"), "5");
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
  await save();
  expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
  await userEvent.type(screen.getByLabelText("Requests a day"), "1");
  expect(screen.queryByText("Saved.")).not.toBeInTheDocument();
});

test("a field that is right again loses its alert when saved", async () => {
  const calls = open(<AiLimit assistant />, { "GET /api/account/ai-limits": limits({}), "POST /api/account/ai-limits": limits({ requests_a_day: 5 }) });
  await userEvent.type(await screen.findByLabelText("Requests a day"), "x");
  await save();
  expect(screen.getByRole("alert")).toBeInTheDocument();
  await userEvent.clear(screen.getByLabelText("Requests a day"));
  await userEvent.type(screen.getByLabelText("Requests a day"), "5");
  await save();
  await waitFor(() => expect(screen.queryByRole("alert")).not.toBeInTheDocument());
  expect(saved(calls)).toEqual([{ requests_a_day: 5, dollars_a_day: null }]);
});

test("says why the limits could not load", async () => {
  open(<AiLimit assistant />, { "GET /api/account/ai-limits": () => json({ detail: "Sign in again." }, 500) });
  expect(await screen.findByRole("alert")).toHaveTextContent("Sign in again.");
  expect(screen.queryByText("Loading")).not.toBeInTheDocument();
});

test("says it is loading while the limits come", async () => {
  open(<AiLimit assistant />, { "GET /api/account/ai-limits": () => new Promise<Response>(() => {}) });
  expect(await screen.findByRole("status")).toHaveTextContent("Loading");
});

test("says why the limits were not saved, and keeps what was typed", async () => {
  open(<AiLimit assistant />, {
    "GET /api/account/ai-limits": limits({}),
    "POST /api/account/ai-limits": () => json({ detail: "The server kept the old limits." }, 422),
  });
  await userEvent.type(await screen.findByLabelText("Requests a day"), "25");
  await save();
  expect(await screen.findByRole("alert")).toHaveTextContent("The server kept the old limits.");
  expect(screen.getByLabelText("Requests a day")).toHaveValue("25");
});

test("turns the buttons off while the limits are being saved", async () => {
  let finish = () => {};
  open(<AiLimit assistant />, {
    "GET /api/account/ai-limits": limits({}),
    "POST /api/account/ai-limits": () =>
      new Promise<Response>((resolve) => {
        finish = () => resolve(json(stored));
      }),
  });
  await userEvent.type(await screen.findByLabelText("Requests a day"), "3");
  await save();
  expect(screen.getByRole("button", { name: "Save the limits" })).toBeDisabled();
  expect(screen.getByRole("button", { name: "Use the default" })).toBeDisabled();
  finish();
  expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
});

test("Use the default keeps the dollars of someone who is not the assistant's owner", async () => {
  const calls = open(<AiLimit assistant={false} />, {
    "GET /api/account/ai-limits": limits({ requests_a_day: 9, dollars_a_day: "0.25" }),
    "POST /api/account/ai-limits": limits({ dollars_a_day: "0.25" }),
  });
  await userEvent.click(await screen.findByRole("button", { name: "Use the default" }));
  await screen.findByRole("status");
  expect(saved(calls)).toEqual([{ requests_a_day: null, dollars_a_day: "0.25" }]);
});
