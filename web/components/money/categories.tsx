"use client";

import { useState, type FormEvent } from "react";
import { Icon } from "@/components/icon";
import { useSession } from "@/components/session";
import { SidePanel } from "@/components/side-panel";
import { Talk } from "@/components/talk";
import { addCategory, type BoardColour } from "@/lib/api";
import { colourName, COLOURS } from "@/lib/boards";
import type { Ctx } from "@/lib/money";
import { CategoryRow } from "./category-row";

const colours = Object.keys(COLOURS) as BoardColour[];

/** The categories in their order, each with its own actions, and a form for a new one. */
export function Categories({ ctx }: { ctx: Ctx }) {
  const { fail } = useSession();
  const [title, setTitle] = useState("");
  const [colour, setColour] = useState<BoardColour>("blue");
  const [kind, setKind] = useState<"spending" | "income">("spending");
  const [adding, setAdding] = useState(false);
  const [busy, setBusy] = useState(false);
  const [news, setNews] = useState("");
  const [error, setError] = useState("");
  const list = ctx.ledger.categories;

  async function add(event: FormEvent) {
    event.preventDefault();
    const name = title.trim();
    setBusy(true);
    setError("");
    setNews("");
    try {
      await addCategory(ctx.ledger.id, { title: name, colour, kind });
      setTitle("");
      setNews(`Added ${name}.`);
      await ctx.reload();
    } catch (failure) {
      setError(fail(failure));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-labelledby="categories-heading" className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h3 id="categories-heading" tabIndex={-1} className="text-base">
          Categories
        </h3>
        {ctx.writable && (
          <button type="button" className="button" onClick={() => setAdding(true)}>
            <Icon name="plus" />
            New category
          </button>
        )}
      </div>
      {news && <p role="status">{news}</p>}
      {error && <p role="alert">{error}</p>}
      <ul className="list" aria-label="Categories">
        {list.map((category, index) => (
          <CategoryRow
            key={category.id}
            ctx={ctx}
            category={category}
            up={index > 0 ? list[index - 1].id : undefined}
            down={index < list.length - 1 ? (list[index + 2]?.id ?? null) : undefined}
            onDone={setNews}
          />
        ))}
      </ul>
      {ctx.writable && (
        <SidePanel title="New category" open={adding} onClose={() => setAdding(false)}>
          <form className="flex flex-col gap-4" onSubmit={add} aria-label="A new category">
            <label className="flex flex-col gap-1">
              Name
              <input className="input" required maxLength={200} disabled={busy} value={title} onChange={(event) => setTitle(event.target.value)} />
              <Talk />
            </label>
            <label className="flex flex-col gap-1">
              Colour
              <select className="input" disabled={busy} value={colour} onChange={(event) => setColour(event.target.value as BoardColour)}>
                {colours.map((name) => (
                  <option key={name} value={name}>
                    {colourName(name)}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex flex-col gap-1">
              Kind
              <select className="input" disabled={busy} value={kind} onChange={(event) => setKind(event.target.value as "spending" | "income")}>
                <option value="spending">Spending</option>
                <option value="income">Income</option>
              </select>
            </label>
            <button className="button self-start" disabled={busy}>
              Add the category
            </button>
          </form>
        </SidePanel>
      )}
    </section>
  );
}
