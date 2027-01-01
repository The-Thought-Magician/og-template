"use client";

import { Talk } from "@/components/talk";
import type { Person } from "@/lib/api";
import type { EntryForm } from "@/lib/money";
import { payerName } from "@/lib/money";
import { ReceiptField } from "./receipt-field";
import { SplitFields } from "./split-fields";

/** The less used fields of an entry: day, who paid, note, split and receipt. Hidden behind "More" in the quick add. */
export function DetailFields({
  form,
  onChange,
  people,
  me,
  decimals,
  attached,
  disabled,
  onReceipt,
}: {
  form: EntryForm;
  onChange: (patch: Partial<EntryForm>) => void;
  people: Person[];
  /** The reader's id, so they see "You" in the list of who paid. */
  me: string;
  decimals: number;
  attached: string;
  disabled: boolean;
  onReceipt: (id: string, name: string) => Promise<void>;
}) {
  return (
    <div className="flex flex-col gap-4 border-t border-border pt-4">
      <label className="flex flex-col gap-1">
        Day
        <input type="date" className="input" required value={form.day} onChange={(event) => onChange({ day: event.target.value })} />
      </label>
      <label className="flex flex-col gap-1">
        Who paid
        <select className="input" value={form.paidBy} onChange={(event) => onChange({ paidBy: event.target.value })}>
          <option value="">Nobody recorded</option>
          {people.map((person) => (
            <option key={person.user_id} value={person.user_id}>
              {payerName(people, person.user_id, me)}
            </option>
          ))}
        </select>
      </label>
      <label className="flex flex-col gap-1">
        Note
        <textarea className="input" rows={2} maxLength={20000} value={form.note} onChange={(event) => onChange({ note: event.target.value })} />
        <Talk />
      </label>
      <SplitFields value={form.split} onChange={(split) => onChange({ split })} people={people} decimals={decimals} disabled={disabled} />
      <ReceiptField label="Receipt" attached={attached} disabled={disabled} onReady={onReceipt} />
    </div>
  );
}
