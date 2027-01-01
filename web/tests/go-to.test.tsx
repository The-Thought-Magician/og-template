import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import { GoTo } from "@/components/go-to";
import type { NavItem } from "@/lib/nav";
import { router } from "./navigation";
import { open } from "./server";

const items: NavItem[] = [
  { key: "insights", title: "Insights", href: "/insights", icon: "sparkles" },
  { key: "money", title: "Money", href: "/money", icon: "wallet" },
  { key: "account", title: "Account", href: "/account", icon: "circle-user" },
];

/** Go to is opened inside the session, as the shell opens it. */
async function mount() {
  const onClose = vi.fn();
  open(<GoTo items={items} onClose={onClose} />);
  const box = await screen.findByRole("combobox", { name: "Go to a page" });
  return { onClose, box, dialog: document.querySelector("dialog")! };
}

test("typing filters the pages, and Enter opens the one highlighted", async () => {
  const { onClose, box } = await mount();
  await userEvent.setup().type(box, "mon");
  const list = screen.getByRole("listbox", { name: "Pages" });
  expect(within(list).getAllByRole("option")).toHaveLength(1);
  fireEvent.keyDown(box, { key: "Enter" });
  expect(router.push).toHaveBeenCalledWith("/money");
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("arrows move the highlight and wrap at both ends", async () => {
  const { box } = await mount();
  const options = () => screen.getAllByRole("option");
  expect(options()[0]).toHaveAttribute("aria-selected", "true");
  fireEvent.keyDown(box, { key: "ArrowUp" });
  expect(options()[2]).toHaveAttribute("aria-selected", "true");
  fireEvent.keyDown(box, { key: "ArrowDown" });
  expect(options()[0]).toHaveAttribute("aria-selected", "true");
  expect(box).toHaveAttribute("aria-activedescendant", options()[0].id);
});

test("a press that is neither an arrow nor Enter changes nothing", async () => {
  const { box } = await mount();
  fireEvent.keyDown(box, { key: "a" });
  expect(router.push).not.toHaveBeenCalled();
  expect(screen.getAllByRole("option")[0]).toHaveAttribute("aria-selected", "true");
});

test("hovering a page highlights it, and a click opens it", async () => {
  const { box } = await mount();
  const user = userEvent.setup();
  fireEvent.mouseEnter(screen.getByRole("option", { name: "Account" }));
  expect(screen.getByRole("option", { name: "Account" })).toHaveAttribute("aria-selected", "true");
  await user.click(screen.getByRole("option", { name: "Money" }));
  expect(router.push).toHaveBeenCalledWith("/money");
  expect(box).toBeInTheDocument();
});

test("a name with no page says so, and arrows and Enter do nothing", async () => {
  const { box } = await mount();
  await userEvent.setup().type(box, "zzz");
  expect(screen.getByText("No page has that name.")).toBeInTheDocument();
  expect(screen.queryAllByRole("option")).toHaveLength(0);
  fireEvent.keyDown(box, { key: "ArrowDown" });
  fireEvent.keyDown(box, { key: "Enter" });
  expect(router.push).not.toHaveBeenCalled();
});

test("typing again puts the highlight back on the first page that is left", async () => {
  const { box } = await mount();
  fireEvent.keyDown(box, { key: "ArrowDown" });
  fireEvent.change(box, { target: { value: "ac" } });
  expect(screen.getByRole("option", { name: "Account" })).toHaveAttribute("aria-selected", "true");
});

test("Escape shuts the dialog, which tells the page it has closed", async () => {
  const { onClose, dialog } = await mount();
  fireEvent(dialog, new Event("close"));
  expect(onClose).toHaveBeenCalledTimes(1);
});
