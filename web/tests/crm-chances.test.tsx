import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, test } from "vitest";
import CrmPage from "@/app/crm/[id]/page";
import { url } from "./navigation";
import { config, json, open } from "./server";

const on = () => json({ ...config, tables: true, crm: true });
const crm = { id: "c1", book_id: "b1", team_id: "t1", title: "Sales", currency: "USD", role: "owner", roles: {}, chances: {}, stale_days: 14 };
const stage = (id: string, name: string) => ({ id, stage: name, count: 0, total: "0", expected: "0", stale: [], stale_count: 0 });
const pipeline = { stages: [stage("s1", "New"), stage("s2", "Talking")], chances: { s1: 10, s2: 30 }, stale_days: 14 };

beforeEach(() => {
  url.id = "c1";
  url.search = "show=settings";
});

describe("the chances in Settings", () => {
  test("the chances can be read again after a save, and a failure to read them is said above the form", async () => {
    const user = userEvent.setup();
    open(
      <CrmPage />,
      {
        "GET /api/config": on,
        "GET /api/crm/c1": () => json(crm),
        "GET /api/crm/c1/pipeline": [() => json(pipeline), () => json({ detail: "The chances cannot be read." }, 500)],
        "POST /api/crm/c1/pipeline": () => new Response(null, { status: 204 }),
      },
    );
    const form = await screen.findByRole("form", { name: "Chances and stale days" });
    await user.click(within(form).getByRole("button", { name: "Save the chances" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("The chances cannot be read.");
    expect(within(form).getByRole("button", { name: "Save the chances" })).toBeEnabled();
  });

  test("a failure to read the chances is said in place of the form", async () => {
    open(<CrmPage />, { "GET /api/config": on, "GET /api/crm/c1": () => json(crm), "GET /api/crm/c1/pipeline": () => json({ detail: "The chances cannot be read." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The chances cannot be read.");
    expect(screen.queryByRole("form", { name: "Chances and stale days" })).toBeNull();
  });
});
