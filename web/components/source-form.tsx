"use client";

import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { api, type Insight, type Source } from "@/lib/api";
import { useSession } from "./session";
import { Talk } from "@/components/talk";

export function SourceForm({ source }: { source: Source }) {
  const { fail } = useSession();
  const router = useRouter();
  const [params, setParams] = useState(() => Object.fromEntries(source.fields.map((field) => [field.name, ""])));
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const shown = useRef(true);

  useEffect(() => {
    shown.current = true;
    return () => {
      shown.current = false;
    };
  }, []);

  async function submit(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      const { id } = await api<Insight>("POST", "/api/insights", { source: source.id, params });
      if (shown.current) router.push(`/insights/${id}`);
    } catch (error) {
      setError(fail(error));
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="flex flex-col gap-4">
      <p>{source.description}</p>
      {source.fields.map((field) => (
        <label key={field.name} className="field">
          {field.label}
          <input
            className="input"
            placeholder={field.placeholder}
            value={params[field.name]}
            onChange={(e) => setParams({ ...params, [field.name]: e.target.value })}
          />
          <Talk />
        </label>
      ))}
      {source.notice && <p className="text-xs text-muted">{source.notice}</p>}
      {error && <p role="alert">{error}</p>}
      <div className="flex flex-wrap items-center gap-3">
        <button className="button" disabled={busy}>
          {busy ? "Working" : "Get insight"}
        </button>
        <p role="status" className="text-xs text-muted">
          {busy && "This can take a minute."}
        </p>
      </div>
    </form>
  );
}
