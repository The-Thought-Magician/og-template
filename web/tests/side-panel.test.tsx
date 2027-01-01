import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { expect, test, vi } from "vitest";
import { SidePanel } from "@/components/side-panel";
import { Tabs } from "@/components/tabs";

test("a closed panel shows nothing", () => {
  render(<SidePanel title="Details" open={false} onClose={vi.fn()}>Body</SidePanel>);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.queryByText("Body")).toBeNull();
});

test("an open panel is named by its title and holds its body; Close tells the page it closed", async () => {
  const onClose = vi.fn();
  render(<SidePanel title="Details" open onClose={onClose}><p>Body</p></SidePanel>);
  expect(screen.getByRole("dialog", { name: "Details" })).toBeInTheDocument();
  expect(screen.getByText("Body")).toBeInTheDocument();
  await userEvent.setup().click(screen.getByRole("button", { name: "Close" }));
  expect(onClose).toHaveBeenCalledTimes(1);
});

test("a wide panel is named and holds its body too", () => {
  render(<SidePanel title="Card" open wide onClose={vi.fn()}>Wide body</SidePanel>);
  expect(screen.getByRole("dialog", { name: "Card" })).toHaveTextContent("Wide body");
});

test("focus goes back to the button that opened the panel", async () => {
  function Host() {
    const [open, setOpen] = useState(false);
    return (
      <>
        <button type="button" onClick={() => setOpen(true)}>
          Open it
        </button>
        <SidePanel title="Details" open={open} onClose={() => setOpen(false)}>
          <button type="button">Inside</button>
        </SidePanel>
      </>
    );
  }
  render(<Host />);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "Open it" }));
  expect(screen.getByRole("button", { name: "Inside" })).toBeInTheDocument();
  await user.click(screen.getByRole("button", { name: "Close" }));
  expect(screen.getByRole("button", { name: "Open it" })).toHaveFocus();
});

test("the tabs are links, the current one is marked, and the others are not", () => {
  const items = [
    { key: "a", title: "Alpha", href: "/x?show=a" },
    { key: "b", title: "Beta", href: "/x?show=b" },
  ];
  render(<Tabs label="Sections" items={items} current="b" />);
  expect(screen.getByRole("navigation", { name: "Sections" })).toBeInTheDocument();
  expect(screen.getByRole("link", { name: "Beta" })).toHaveAttribute("aria-current", "page");
  expect(screen.getByRole("link", { name: "Alpha" })).not.toHaveAttribute("aria-current");
  expect(screen.getByRole("link", { name: "Alpha" })).toHaveAttribute("href", "/x?show=a");
});
