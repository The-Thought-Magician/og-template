import { COMMON_CURRENCIES, OTHER } from "@/lib/money";

/** A currency from the common ones, or "Other" with three letters typed in a box beside it. */
export function CurrencyPicker({
  choice,
  other,
  disabled,
  onChoice,
  onOther,
}: {
  choice: string;
  other: string;
  disabled: boolean;
  onChoice: (choice: string) => void;
  onOther: (other: string) => void;
}) {
  return (
    <>
      <label className="flex flex-col gap-1">
        Currency
        <select className="input" disabled={disabled} value={choice} onChange={(event) => onChoice(event.target.value)}>
          {COMMON_CURRENCIES.map((code) => (
            <option key={code} value={code}>
              {code}
            </option>
          ))}
          <option value={OTHER}>Other</option>
        </select>
      </label>
      {choice === OTHER && (
        <label className="flex flex-col gap-1">
          Currency code
          <input className="input" required maxLength={3} disabled={disabled} value={other} onChange={(event) => onOther(event.target.value)} />
        </label>
      )}
    </>
  );
}
