"use client";

import { useState } from "react";
import { type Crm, type CrmPipeline, crmApi } from "@/lib/api";
import { useAct } from "./use-act";

const WHOLE = /^\d+$/;

/** The owner's chance of each stage, in per cent, and the days a deal may stand before it is said to be stale. */
export function ChancesForm({ crm, pipeline, onSaved }: { crm: Crm; pipeline: CrmPipeline; onSaved: () => void }) {
  const [chances, setChances] = useState(() => Object.fromEntries(pipeline.stages.map((stage) => [stage.id, String(pipeline.chances[stage.id] ?? 0)])));
  const [days, setDays] = useState(String(pipeline.stale_days));
  const [problem, setProblem] = useState("");
  const { act, busy, error, news } = useAct(onSaved);

  async function save(event: React.FormEvent) {
    event.preventDefault();
    const ids = pipeline.stages.map((stage) => stage.id);
    const valid = ids.every((id) => WHOLE.test(chances[id]) && Number(chances[id]) <= 100) && WHOLE.test(days) && Number(days) >= 1 && Number(days) <= 365;
    if (!valid) {
      setProblem("Use whole numbers: 0 to 100 for each chance, and 1 to 365 days.");
      return;
    }
    setProblem("");
    const next = Object.fromEntries(ids.map((id) => [id, Number(chances[id])]));
    await act(() => crmApi.setPipeline(crm.id, { chances: next, stale_days: Number(days) }), "Saved the chances.");
  }

  return (
    <section aria-labelledby="chances-title" className="panel max-w-xl">
      <h3 id="chances-title" className="text-base">
        Chances and stale days
      </h3>
      <form aria-label="Chances and stale days" className="mt-3 flex flex-col gap-4" onSubmit={save}>
        {news && <p role="status">{news}</p>}
        {(problem || error) && <p role="alert">{problem || error}</p>}
        {/* The chances are short numbers, so they sit in two columns rather than one long list of wide boxes. */}
        <div className="grid grid-cols-2 gap-x-4 gap-y-3 sm:max-w-md">
          {pipeline.stages.map((stage) => (
            <label key={stage.id} className="flex flex-col gap-1">
              Chance of {stage.stage}, per cent
              <input
                className="input max-w-32"
                inputMode="numeric"
                value={chances[stage.id]}
                onChange={(event) => setChances({ ...chances, [stage.id]: event.target.value })}
              />
            </label>
          ))}
        </div>
        <label className="flex flex-col gap-1">
          Days in a stage before a deal is said to stand too long
          <input className="input" inputMode="numeric" value={days} onChange={(event) => setDays(event.target.value)} />
        </label>
        <button className="button self-start" disabled={busy}>
          Save the chances
        </button>
      </form>
    </section>
  );
}
