"use client";

import { useId, useState } from "react";
import { Icon } from "@/components/icon";
import { Talk } from "@/components/talk";
import { payerName, type Ctx, type EntryFilter } from "@/lib/money";

/**
 * The filters of the list: a search box, and three compact selects beside it (category, who paid, kind). Each change is one filter.
 * On a phone the search box is alone, and a "Filter" button shows the selects.
 */
export function EntryFilters({ ctx, filter, onChange }: { ctx: Ctx; filter: EntryFilter; onChange: (filter: EntryFilter) => void }) {
  const set = (patch: EntryFilter) => onChange({ ...filter, ...patch });
  const [more, setMore] = useState(false);
  const searchId = useId();
  const categoryId = useId();
  const personId = useId();
  const kindId = useId();
  return (
    <form className="flex flex-wrap items-start gap-2" aria-label="Filter the entries" onSubmit={(event) => event.preventDefault()}>
      <div className="min-w-40 flex-1">
        <label htmlFor={searchId} className="relative block">
          <span className="sr-only">Search entries</span>
          <Icon name="search" className="pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2 text-muted" />
          <input id={searchId} type="search" className="input pl-9" placeholder="Search entries" value={filter.text ?? ""} onChange={(event) => set({ text: event.target.value })} />
        </label>
        <Talk />
      </div>
      <button type="button" className="button-quiet shrink-0 whitespace-nowrap sm:hidden" aria-expanded={more} aria-controls="entry-selects" onClick={() => setMore(!more)}>
        <Icon name="list-filter" />
        Filter
      </button>
      <div id="entry-selects" className={`${more ? "flex" : "hidden"} w-full flex-wrap gap-2 sm:flex sm:w-auto`}>
        <label htmlFor={categoryId} className="sr-only">
          Category
        </label>
        <select id={categoryId} className="input w-auto max-w-36 px-2" value={filter.category ?? ""} onChange={(event) => set({ category: event.target.value })}>
          <option value="">All categories</option>
          {ctx.ledger.categories.map((category) => (
            <option key={category.id} value={category.id}>
              {category.title}
            </option>
          ))}
        </select>
        <label htmlFor={personId} className="sr-only">
          Who paid
        </label>
        <select id={personId} className="input w-auto max-w-36 px-2" value={filter.person ?? ""} onChange={(event) => set({ person: event.target.value })}>
          <option value="">Everyone</option>
          {ctx.people.map((person) => (
            <option key={person.user_id} value={person.user_id}>
              {payerName(ctx.people, person.user_id, ctx.me)}
            </option>
          ))}
        </select>
        <label htmlFor={kindId} className="sr-only">
          Kind
        </label>
        <select id={kindId} className="input w-auto max-w-36 px-2" value={filter.kind ?? ""} onChange={(event) => set({ kind: (event.target.value || undefined) as EntryFilter["kind"] })}>
          <option value="">In and out</option>
          <option value="spending">Spending</option>
          <option value="income">Income</option>
        </select>
      </div>
    </form>
  );
}
