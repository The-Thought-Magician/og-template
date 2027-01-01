"use client";

import { Talk } from "@/components/talk";
import type { EntryFilter } from "@/lib/money";
import type { Ctx } from "@/lib/money";

/** The filters of the list: words, category, the person who paid, and kind. Each change is one filter. */
export function EntryFilters({ ctx, filter, onChange }: { ctx: Ctx; filter: EntryFilter; onChange: (filter: EntryFilter) => void }) {
  const set = (patch: EntryFilter) => onChange({ ...filter, ...patch });
  return (
    <form className="mt-6 grid gap-3 sm:grid-cols-4" aria-label="Filter the entries" onSubmit={(event) => event.preventDefault()}>
      <label className="flex flex-col gap-1">
        Words in what
        <input type="search" className="input" value={filter.text ?? ""} onChange={(event) => set({ text: event.target.value })} />
        <Talk />
      </label>
      <label className="flex flex-col gap-1">
        Category
        <select className="input" value={filter.category ?? ""} onChange={(event) => set({ category: event.target.value })}>
          <option value="">All categories</option>
          {ctx.ledger.categories.map((category) => (
            <option key={category.id} value={category.id}>
              {category.title}
            </option>
          ))}
        </select>
      </label>
      <label className="flex flex-col gap-1">
        Who paid
        <select className="input" value={filter.person ?? ""} onChange={(event) => set({ person: event.target.value })}>
          <option value="">Everyone</option>
          {ctx.people.map((person) => (
            <option key={person.user_id} value={person.user_id}>
              {person.name ?? "Team member"}
            </option>
          ))}
        </select>
      </label>
      <label className="flex flex-col gap-1">
        Kind
        <select className="input" value={filter.kind ?? ""} onChange={(event) => set({ kind: (event.target.value || undefined) as EntryFilter["kind"] })}>
          <option value="">Money in and out</option>
          <option value="spending">Spending</option>
          <option value="income">Income</option>
        </select>
      </label>
    </form>
  );
}
