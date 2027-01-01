"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { Icon } from "@/components/icon";
import { Talk } from "@/components/talk";
import { useSession } from "@/components/session";
import { SidePanel } from "@/components/side-panel";
import { crmApi, type TeamSummary } from "@/lib/api";

/** A button for a new CRM in one team. Its panel holds a name and a currency, and the page goes to the new CRM when it is made. */
export function MakeCrm({ team }: { team: TeamSummary }) {
  const [open, setOpen] = useState(false);

  return (
    <>
      <button type="button" className="button" onClick={() => setOpen(true)}>
        <Icon name="plus" />
        New CRM
      </button>
      <SidePanel title={`New CRM in ${team.name}`} open={open} onClose={() => setOpen(false)}>
        <MakeCrmForm team={team} />
      </SidePanel>
    </>
  );
}

function MakeCrmForm({ team }: { team: TeamSummary }) {
  const { fail } = useSession();
  const router = useRouter();
  const [title, setTitle] = useState("");
  const [currency, setCurrency] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function make(event: React.FormEvent) {
    event.preventDefault();
    if (!/^[A-Z]{3}$/.test(currency)) {
      setError("Use three capital letters for the currency, such as USD.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      const made = await crmApi.make(team.id, title.trim(), currency);
      router.push(`/crm/${made.id}`);
    } catch (failure) {
      setError(fail(failure));
      setBusy(false);
    }
  }

  return (
    <form aria-label={`Make a CRM in ${team.name}`} className="flex flex-col gap-4" onSubmit={make}>
      {error && <p role="alert">{error}</p>}
      <label className="flex flex-col gap-1">
        CRM name
        <input className="input" required maxLength={200} value={title} onChange={(event) => setTitle(event.target.value)} />
        <Talk />
      </label>
      <label className="flex flex-col gap-1">
        Currency
        <input
          className="input"
          required
          maxLength={3}
          placeholder="USD"
          value={currency}
          onChange={(event) => setCurrency(event.target.value.toUpperCase())}
        />
        <span className="text-sm text-muted">Three letters, such as USD, EUR or INR.</span>
      </label>
      <button className="button self-start" disabled={busy}>
        Make the CRM
      </button>
    </form>
  );
}
