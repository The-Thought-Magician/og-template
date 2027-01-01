"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { Talk } from "@/components/talk";
import { api, type ApiError, type Crm, type CrmStage, crmApi } from "@/lib/api";

/**
 * The form of a new deal, shown in the New deal panel. It adds one row to the deals table, with only the cells that are filled in.
 * Lost is not offered as a stage, since a lost deal needs its reason. A failed save stays in the form, with what was typed.
 */
export function NewDeal({ crm, stage, onAdded }: { crm: Crm; stage: string; onAdded: (title: string) => void }) {
  const { fail } = useSession();
  const lostId = crm.roles["deals.lost"];
  const [stages, setStages] = useState<CrmStage[] | null>(null);
  const [loadError, setLoadError] = useState("");
  const [title, setTitle] = useState("");
  const [value, setValue] = useState("");
  // An empty choice means the first stage, which is the stage a new deal starts in.
  const [chosen, setChosen] = useState(stage);
  const [closeDay, setCloseDay] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    crmApi.pipeline(crm.id).then(
      (pipeline) => setStages(pipeline.stages.filter((item) => item.id !== lostId)),
      (failure: ApiError) => setLoadError(fail(failure)),
    );
  }, [crm.id, lostId, fail]);

  const picked = chosen || stages?.[0]?.id || "";

  async function save(event: React.FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const name = title.trim();
    const cells: Record<string, unknown> = { [crm.roles["deals.title"]]: name, [crm.roles["deals.stage"]]: picked };
    if (value.trim()) cells[crm.roles["deals.value"]] = value.trim();
    if (closeDay) cells[crm.roles["deals.close_day"]] = closeDay;
    setBusy(true);
    setError("");
    try {
      await api("POST", `/api/tables/${crm.roles.deals}/rows`, { rows: [{ cells }] });
      // The panel closes on success, so nothing is set after it.
      onAdded(name);
    } catch (failure) {
      setError(fail(failure));
      setBusy(false);
    }
  }

  return (
    <form className="flex flex-col gap-4" onSubmit={(event) => void save(event)}>
      <label className="flex flex-col gap-1">
        Title
        <input className="input" required value={title} onChange={(event) => setTitle(event.target.value)} />
        <Talk />
      </label>
      <label className="flex flex-col gap-1">
        Value
        <input className="input" inputMode="decimal" value={value} onChange={(event) => setValue(event.target.value)} />
      </label>
      <label className="flex flex-col gap-1">
        Stage
        <select className="input" value={picked} disabled={!stages} onChange={(event) => setChosen(event.target.value)}>
          {stages?.map((item) => (
            <option key={item.id} value={item.id}>
              {item.stage}
            </option>
          ))}
        </select>
      </label>
      <label className="flex flex-col gap-1">
        Close day
        <input type="date" className="input" value={closeDay} onChange={(event) => setCloseDay(event.target.value)} />
      </label>
      {!stages && !loadError && <p role="status">Loading</p>}
      {loadError && <p role="alert">{loadError}</p>}
      {error && <p role="alert">{error}</p>}
      <button type="submit" className="button self-start" disabled={busy || !stages}>
        Add deal
      </button>
    </form>
  );
}
