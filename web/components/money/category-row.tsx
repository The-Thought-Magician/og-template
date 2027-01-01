"use client";

import { useId, useState, type FormEvent } from "react";
import { Ask } from "@/components/ask";
import { Icon } from "@/components/icon";
import { useSession } from "@/components/session";
import { Talk } from "@/components/talk";
import { changeCategory, deleteCategory, mergeCategory, placeCategory, type BoardColour, type Category } from "@/lib/api";
import { colourName, COLOURS } from "@/lib/boards";
import type { Ctx } from "@/lib/money";

const colours = Object.keys(COLOURS) as BoardColour[];

/**
 * One category: move it, archive it, rename it, merge it into another of its kind, or delete it. `up` and `down` are the
 * place to move it before (null: to the end); undefined means it cannot move that way.
 */
export function CategoryRow({ ctx, category, up, down, onDone }: { ctx: Ctx; category: Category; up?: string; down?: string | null; onDone: (message: string) => void }) {
  const { fail } = useSession();
  const [editing, setEditing] = useState(false);
  const [title, setTitle] = useState(category.title);
  const [colour, setColour] = useState<BoardColour>(category.colour);
  const [into, setInto] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  // The rare actions are behind the row's ellipsis button, so a row shows one control until it is opened.
  const [more, setMore] = useState(false);
  const panel = useId();
  const targets = ctx.ledger.categories.filter((item) => item.id !== category.id && item.kind === category.kind && !item.archived);

  // Runs one change. True when it worked; a failure stays in this row.
  async function act(change: () => Promise<unknown>, done: string): Promise<boolean> {
    setBusy(true);
    setError("");
    try {
      await change();
      onDone(done);
      await ctx.reload();
      return true;
    } catch (failure) {
      setError(fail(failure));
      return false;
    } finally {
      setBusy(false);
    }
  }

  function save(event: FormEvent) {
    event.preventDefault();
    setEditing(false);
    void act(() => changeCategory(category.id, { title: title.trim(), colour }), `Saved ${title.trim()}.`);
  }

  const merged = ctx.ledger.categories.find((item) => item.id === into);

  return (
    <li className="flex flex-col gap-3 px-3 py-3">
      <div className="flex items-center gap-2">
        <div className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-2 gap-y-1">
          <h4 className="text-base">{category.title}</h4>
          <span className="text-sm text-muted">
            {category.kind === "income" ? "Income" : "Spending"}
            {category.archived ? ", archived" : ""}
          </span>
          <span className="text-sm text-muted">Colour: {colourName(category.colour)}</span>
        </div>
        {ctx.writable && (
          <button type="button" className="icon-button" aria-label={`More for ${category.title}`} aria-expanded={more} aria-controls={panel} onClick={() => setMore(!more)}>
            <Icon name="ellipsis" />
          </button>
        )}
      </div>
      {ctx.writable && more && (
        <div id={panel} className="flex flex-col gap-3">
          <div className="flex flex-wrap gap-2">
            <button type="button" className="button-quiet" disabled={busy || up === undefined} onClick={() => act(() => placeCategory(category.id, up!), `Moved ${category.title} up.`)}>
              Move {category.title} up
            </button>
            <button type="button" className="button-quiet" disabled={busy || down === undefined} onClick={() => act(() => placeCategory(category.id, down ?? null), `Moved ${category.title} down.`)}>
              Move {category.title} down
            </button>
            <button type="button" className="button-quiet" disabled={busy} onClick={() => setEditing(!editing)}>
              Change {category.title}
            </button>
            <button
              type="button"
              className="button-quiet"
              disabled={busy}
              onClick={() => act(() => changeCategory(category.id, { archived: !category.archived }), category.archived ? `Brought back ${category.title}.` : `Archived ${category.title}.`)}
            >
              {category.archived ? `Bring back ${category.title}` : `Archive ${category.title}`}
            </button>
          </div>
          {editing && (
            <form className="flex max-w-md flex-col gap-3" onSubmit={save} aria-label={`Change ${category.title}`}>
              <label className="flex flex-col gap-1">
                Name
                <input className="input" required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} />
                <Talk />
              </label>
              <label className="flex flex-col gap-1">
                Colour
                <select className="input" value={colour} onChange={(event) => setColour(event.target.value as BoardColour)}>
                  {colours.map((name) => (
                    <option key={name} value={name}>
                      {colourName(name)}
                    </option>
                  ))}
                </select>
              </label>
              <button className="button self-start" disabled={busy}>
                Save the change
              </button>
            </form>
          )}
          <div className="flex flex-wrap items-end gap-2">
            <label className="flex flex-col gap-1">
              Merge into
              <select className="input" disabled={busy || targets.length === 0} value={into} onChange={(event) => setInto(event.target.value)}>
                <option value="">Choose a category</option>
                {targets.map((item) => (
                  <option key={item.id} value={item.id}>
                    {item.title}
                  </option>
                ))}
              </select>
            </label>
            {merged && (
              <Ask
                label={`Merge ${category.title} into ${merged.title}`}
                question={`Merge ${category.title} into ${merged.title}? Its entries and repeating entries move there, and ${category.title} is removed.`}
                yes="Merge them"
                no="Keep both"
                disabled={busy}
                onYes={() => act(() => mergeCategory(category.id, merged.id), `Merged ${category.title} into ${merged.title}.`)}
              />
            )}
            <Ask
              label={`Delete ${category.title}`}
              question={`Delete ${category.title}? A category in use cannot be deleted.`}
              yes="Delete it"
              no="Keep it"
              disabled={busy}
              onYes={async () => {
                // The row goes away with the delete, so focus moves to the list's heading.
                if (await act(() => deleteCategory(category.id), `Deleted ${category.title}.`)) document.getElementById("categories-heading")!.focus();
              }}
            />
          </div>
        </div>
      )}
      {error && <p role="alert">{error}</p>}
    </li>
  );
}
