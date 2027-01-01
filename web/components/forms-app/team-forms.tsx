"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { DescribeForm } from "@/components/forms-app/describe-form";
import { MakeForm } from "@/components/forms-app/make-form";
import { Time } from "@/components/time";
import { useSession } from "@/components/session";
import { formApps, type ApiError, type FormAppSummary, type TeamSummary } from "@/lib/api";
import { stateWords } from "@/lib/form-design";

/** One team's forms, with whether each takes answers, and the ways to make one. A failure stays in this team. */
export function TeamForms({ team }: { team: TeamSummary }) {
  const { config, fail } = useSession();
  const [forms, setForms] = useState<FormAppSummary[] | null>(null);
  const [error, setError] = useState("");
  const member = team.role !== "viewer";

  const load = useCallback(
    () => formApps.list(team.id).then(setForms, (failure: ApiError) => setError(fail(failure))),
    [team.id, fail],
  );

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <section aria-labelledby={`team-${team.id}`} className="mt-10">
      <h2 id={`team-${team.id}`}>{team.name}</h2>
      {error && (
        <p role="alert" className="mt-2">
          {error}
        </p>
      )}
      {!forms && !error && (
        <p role="status" className="mt-2">
          Loading
        </p>
      )}
      {forms?.length === 0 && (
        <p className="mt-2">{member ? "No forms yet. Make one below." : "No forms yet. A member of the team can make one."}</p>
      )}
      {forms && forms.length > 0 && (
        <ul className="mt-2 divide-y divide-border">
          {forms.map((form) => (
            <li key={form.id} className="flex flex-wrap items-center gap-x-4 gap-y-1 py-2">
              <Link href={`/forms/${form.id}`} className="link">
                {form.title}
              </Link>
              <span>{stateWords(form)}</span>
              <span>{form.answers === 1 ? "1 answer" : `${form.answers} answers`}</span>
              {form.last_answer && (
                <span>
                  Last answer <Time at={form.last_answer} />
                </span>
              )}
            </li>
          ))}
        </ul>
      )}
      {member && <MakeForm team={team} />}
      {member && config.ai && <DescribeForm team={team} />}
    </section>
  );
}
