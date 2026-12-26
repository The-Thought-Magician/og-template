import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { expect, test, vi } from "vitest";
import { Ask } from "@/components/ask";

const question = { label: "Delete", question: "Delete it?", yes: "Yes, delete", no: "Keep it" };
const button = () => screen.getByRole("button", { name: "Delete" });

/** A change that the test finishes by hand. */
function slow() {
  let finish!: () => void;
  const done = new Promise<void>((resolve) => {
    finish = resolve;
  });
  return { run: vi.fn(() => done), finish };
}

/** Something else on the page that can take the focus. */
function outside() {
  const element = document.createElement("input");
  document.body.append(element);
  return element;
}

test("asks before it acts", async () => {
  const onYes = vi.fn();
  render(<Ask {...question} disabled={false} onYes={onYes} />);
  await userEvent.click(button());
  expect(screen.getByRole("group", { name: "Delete it?" })).toBeInTheDocument();
  expect(onYes).not.toHaveBeenCalled();
});

test("Keep it gives focus back to the button", async () => {
  render(<Ask {...question} disabled={false} onYes={vi.fn()} />);
  await userEvent.click(button());
  await userEvent.click(screen.getByRole("button", { name: "Keep it" }));
  expect(button()).toHaveFocus();
});

test("after a yes, focus waits until the change is done", async () => {
  const change = slow();
  render(<Ask {...question} disabled={false} onYes={change.run} />);
  await userEvent.click(button());
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  expect(button()).not.toHaveFocus();
  await act(async () => change.finish());
  await waitFor(() => expect(button()).toHaveFocus());
});

test("while the change disables the button, focus waits for the button to be enabled", async () => {
  const change = slow();
  const view = render(<Ask {...question} disabled={false} onYes={change.run} />);
  await userEvent.click(button());
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  view.rerender(<Ask {...question} disabled onYes={change.run} />);
  await act(async () => change.finish());
  expect(button()).not.toHaveFocus();
  view.rerender(<Ask {...question} disabled={false} onYes={change.run} />);
  expect(button()).toHaveFocus();
});

test("after a yes, focus does not go back when something else has it", async () => {
  const change = slow();
  const other = outside();
  render(<Ask {...question} disabled={false} onYes={change.run} />);
  await userEvent.click(button());
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  other.focus();
  await act(async () => change.finish());
  expect(other).toHaveFocus();
  other.remove();
});

test("focus goes back once: a later render does not take it again", async () => {
  const other = outside();
  const view = render(<Ask {...question} disabled={false} onYes={vi.fn()} />);
  await userEvent.click(button());
  await userEvent.click(screen.getByRole("button", { name: "Keep it" }));
  expect(button()).toHaveFocus();
  other.focus();
  view.rerender(<Ask {...question} disabled={false} onYes={vi.fn()} />);
  expect(other).toHaveFocus();
  other.remove();
});

test("a change that removes the button leaves nothing to focus", async () => {
  function Removes() {
    const [shown, setShown] = useState(true);
    return shown ? <Ask {...question} disabled={false} onYes={() => setShown(false)} /> : <p>Removed</p>;
  }
  render(<Removes />);
  await userEvent.click(button());
  await userEvent.click(screen.getByRole("button", { name: "Yes, delete" }));
  expect(screen.getByText("Removed")).toBeInTheDocument();
  expect(document.activeElement).toBe(document.body);
});
