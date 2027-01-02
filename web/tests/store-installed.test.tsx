import { screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, test } from "vitest";
import { Installed } from "@/components/store/installed";
import { json, open } from "./server";

const row = (id: string, status: string, extra: Record<string, unknown> = {}) => ({
  id,
  slug: "twenty",
  name: "Twenty",
  status,
  services: ["twenty-server"],
  volumes: ["twenty-data"],
  images: ["twentyhq/twenty:1"],
  ports: { "twenty-server": 20000 },
  addresses: [],
  last_error: null,
  created_at: "2027-01-01T00:00:00Z",
  updated_at: "2027-01-01T00:00:00Z",
  ...extra,
});
const LIST = "GET /api/store/installed";
const DELETE_KEEP = "DELETE /api/store/installed/i1?erase_data=false";
const DELETE_ERASE = "DELETE /api/store/installed/i1?erase_data=true";

describe("the installed apps", () => {
  test("each install shows its name, its status and its port on this machine only", async () => {
    open(<Installed />, { [LIST]: () => json({ apps: [row("i1", "running")] }) });
    const list = await screen.findByRole("list", { name: "Installed apps" });
    expect(within(list).getByRole("link", { name: "Twenty" })).toHaveAttribute("href", "/store/twenty");
    expect(within(list).getByText("Running")).toBeInTheDocument();
    expect(within(list).getByText("twenty-server: 127.0.0.1:20000, on this machine only")).toBeInTheDocument();
    expect(within(list).getByRole("button", { name: "Stop" })).toBeInTheDocument();
    expect(within(list).getByRole("button", { name: "Update" })).toBeInTheDocument();
  });

  test("with nothing installed, the page says so and points to the store", async () => {
    open(<Installed />, { [LIST]: () => json({ apps: [] }) });
    expect(await screen.findByText(/No app is installed yet/)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Browse the store" })).toHaveAttribute("href", "/store");
  });

  test("a failed load shows the server's sentence", async () => {
    open(<Installed />, { [LIST]: () => json({ detail: "The store is not reachable right now." }, 500) });
    expect(await screen.findByRole("alert")).toHaveTextContent("The store is not reachable right now.");
  });

  test("a stopped app can start, and a running one can stop, each answer replacing the row", async () => {
    const user = userEvent.setup();
    const calls = open(<Installed />, {
      [LIST]: () => json({ apps: [row("i1", "running")] }),
      "POST /api/store/installed/i1/stop": () => json(row("i1", "stopped")),
      "POST /api/store/installed/i1/start": () => json(row("i1", "running")),
    });
    await user.click(await screen.findByRole("button", { name: "Stop" }));
    expect(await screen.findByText("Stopped")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Start" }));
    expect(await screen.findByText("Running")).toBeInTheDocument();
    expect(calls.filter((call) => call.route.startsWith("POST")).map((call) => call.route)).toEqual(["POST /api/store/installed/i1/stop", "POST /api/store/installed/i1/start"]);
  });

  test("an update is sent to its route and the row shows the answer", async () => {
    const user = userEvent.setup();
    const calls = open(<Installed />, {
      [LIST]: () => json({ apps: [row("i1", "failed", { last_error: "The app did not finish. The server log has the details." })] }),
      "POST /api/store/installed/i1/update": () => json(row("i1", "running")),
    });
    expect(await screen.findByText("The app did not finish. The server log has the details.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Stop" })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Start" })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Update" }));
    expect(await screen.findByText("Running")).toBeInTheDocument();
    expect(calls.at(-1)?.route).toBe("POST /api/store/installed/i1/update");
  });

  test("a step the store refuses shows its sentence in the row and leaves the status", async () => {
    const user = userEvent.setup();
    open(<Installed />, {
      [LIST]: () => json({ apps: [row("i1", "running")] }),
      "POST /api/store/installed/i1/stop": () => json({ detail: "Only a running app can be stopped." }, 409),
    });
    await user.click(await screen.findByRole("button", { name: "Stop" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Only a running app can be stopped.");
    expect(screen.getByText("Running")).toBeInTheDocument();
  });

  test("while the server works on an app, no step can start and the row says so", async () => {
    open(<Installed />, { [LIST]: () => json({ apps: [row("i1", "updating", { updated_at: new Date().toISOString() })] }) });
    expect(await screen.findByText("The server is still working on this. Refresh the list to see the result.")).toBeInTheDocument();
    const list = screen.getByRole("list", { name: "Installed apps" });
    expect(within(list).queryByRole("button", { name: /^(Start|Stop|Update|Remove)$/ })).not.toBeInTheDocument();
  });

  test("removing keeps the data unless the box is ticked, and the row leaves the list", async () => {
    const user = userEvent.setup();
    const calls = open(<Installed />, {
      [LIST]: () => json({ apps: [row("i1", "running")] }),
      [DELETE_KEEP]: () => json(row("i1", "removed")),
    });
    await user.click(await screen.findByRole("button", { name: "Remove" }));
    const form = screen.getByRole("form", { name: "Remove Twenty" });
    expect(within(form).getByRole("checkbox")).not.toBeChecked();
    await user.click(within(form).getByRole("button", { name: "Remove Twenty" }));
    expect(await screen.findByText(/No app is installed yet/)).toBeInTheDocument();
    expect(calls.at(-1)?.route).toBe(DELETE_KEEP);
  });

  test("ticking the box erases the data and the secrets too", async () => {
    const user = userEvent.setup();
    const calls = open(<Installed />, {
      [LIST]: () => json({ apps: [row("i1", "stopped")] }),
      [DELETE_ERASE]: () => json(row("i1", "removed")),
    });
    await user.click(await screen.findByRole("button", { name: "Remove" }));
    const form = screen.getByRole("form", { name: "Remove Twenty" });
    await user.click(within(form).getByRole("checkbox"));
    await user.click(within(form).getByRole("button", { name: "Remove Twenty" }));
    expect(await screen.findByText(/No app is installed yet/)).toBeInTheDocument();
    expect(calls.at(-1)?.route).toBe(DELETE_ERASE);
  });

  test("keeping it closes the question without a call", async () => {
    const user = userEvent.setup();
    const calls = open(<Installed />, { [LIST]: () => json({ apps: [row("i1", "running")] }) });
    await user.click(await screen.findByRole("button", { name: "Remove" }));
    await user.click(screen.getByRole("button", { name: "Keep it" }));
    expect(screen.getByRole("button", { name: "Remove" })).toBeInTheDocument();
    expect(calls.some((call) => call.route.startsWith("DELETE"))).toBe(false);
  });

  test("a removal the store refuses keeps the row and shows why", async () => {
    const user = userEvent.setup();
    open(<Installed />, {
      [LIST]: () => json({ apps: [row("i1", "running")] }),
      [DELETE_KEEP]: () => json({ detail: "Another step is still running." }, 409),
    });
    await user.click(await screen.findByRole("button", { name: "Remove" }));
    await user.click(within(screen.getByRole("form", { name: "Remove Twenty" })).getByRole("button", { name: "Remove Twenty" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Another step is still running.");
    expect(screen.getByText("Running")).toBeInTheDocument();
  });

  test("a removed app leaves the list, and the other apps keep their rows", async () => {
    const user = userEvent.setup();
    open(<Installed />, {
      [LIST]: () => json({ apps: [row("i1", "running"), row("i2", "stopped", { slug: "libredesk", name: "Libredesk" })] }),
      [DELETE_KEEP]: () => json(row("i1", "removed")),
    });
    const list = await screen.findByRole("list", { name: "Installed apps" });
    expect(list.children).toHaveLength(2);
    const [first] = within(list).getAllByRole("button", { name: "Remove" });
    await user.click(first);
    await user.click(screen.getByRole("button", { name: "Remove Twenty" }));
    expect(await screen.findByRole("link", { name: "Libredesk" })).toBeInTheDocument();
    expect(screen.queryByRole("link", { name: "Twenty" })).not.toBeInTheDocument();
  });

  test("a step on one app leaves the other apps as they were", async () => {
    const user = userEvent.setup();
    const libredesk = row("i2", "running", { slug: "libredesk", name: "Libredesk" });
    open(<Installed />, {
      [LIST]: () => json({ apps: [row("i1", "running"), libredesk] }),
      "POST /api/store/installed/i1/stop": () => json(row("i1", "stopped")),
    });
    const list = await screen.findByRole("list", { name: "Installed apps" });
    await user.click(within(list).getAllByRole("button", { name: "Stop" })[0]);
    expect(await screen.findByText("Stopped")).toBeInTheDocument();
    expect(within(list).getByText("Running")).toBeInTheDocument();
    expect(list.children).toHaveLength(2);
  });

  test("Refresh reads the list again", async () => {
    const user = userEvent.setup();
    const calls = open(<Installed />, {
      [LIST]: [() => json({ apps: [row("i1", "updating", { updated_at: new Date().toISOString() })] }), () => json({ apps: [row("i1", "running")] })],
    });
    await screen.findByText("Updating");
    await user.click(screen.getByRole("button", { name: "Refresh" }));
    expect(await screen.findByText("Running")).toBeInTheDocument();
    expect(calls.filter((call) => call.route === LIST)).toHaveLength(2);
  });
});
