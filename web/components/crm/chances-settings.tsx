"use client";

import { useEffect, useState } from "react";
import { useSession } from "@/components/session";
import { type ApiError, type Crm, type CrmPipeline, crmApi } from "@/lib/api";
import { ChancesForm } from "./chances-form";

/** The owner's chances and stale days, in Settings. They are read again after each save. */
export function ChancesSettings({ crm }: { crm: Crm }) {
  const { fail } = useSession();
  const [pipeline, setPipeline] = useState<CrmPipeline | null>(null);
  const [problem, setProblem] = useState("");
  const [saves, setSaves] = useState(0);

  useEffect(() => {
    crmApi.pipeline(crm.id).then(
      (answer) => {
        setPipeline(answer);
        setProblem("");
      },
      (failure: ApiError) => setProblem(fail(failure)),
    );
  }, [crm.id, saves, fail]);

  if (!pipeline) return <p role={problem ? "alert" : "status"}>{problem || "Loading"}</p>;
  return (
    <>
      {problem && <p role="alert">{problem}</p>}
      <ChancesForm crm={crm} pipeline={pipeline} onSaved={() => setSaves((count) => count + 1)} />
    </>
  );
}
