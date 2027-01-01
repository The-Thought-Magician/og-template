"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { DescribeForm } from "@/components/forms-app/describe-form";
import { MakeForm } from "@/components/forms-app/make-form";
import { Empty } from "@/components/empty";
import { Icon } from "@/components/icon";
import { SidePanel } from "@/components/side-panel";
import { Time } from "@/components/time";
import { useSession } from "@/components/session";
import { formApps, type ApiError, type FormAppSummary, type TeamSummary } from "@/lib/api";
import { stateWords } from "@/lib/form-design";

/**
 * One team's forms as a list, with whether each takes answers. Making a form, or describing one, opens a side
 * panel, so the list stays in place. A failure stays in this team.
 */
export function TeamForms({ team }: { team: TeamSummary }) {
  const { config, fail } = useSession();
  const [forms, setForms] = useState<FormAppSummary[] | null>(null);
  const [error, setError] = useState("");
  const [making, setMaking] = useState(false);
  const [describing, setDescribing] = useState(false);
  const member = team.role !== "viewer";

  const load = useCallback(
    () => formApps.list(team.id).then(setForms, (failure: ApiError) => setError(fail(failure))),
    [team.id, fail],
  );

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <section aria-labelledby={`team-${team.id}`} className="grid gap-3">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <h2 id={`team-${team.id}`} className="text-base font-medium">
          {team.name}
        </h2>
        {member && (
          <div className="flex flex-wrap items-center gap-2">
            {config.ai && (
              <button type="button" className="button-quiet" onClick={() => setDescribing(true)}>
                Describe a form
              </button>
            )}
            <button type="button" className="button" onClick={() => setMaking(true)}>
              <Icon name="plus" />
              Make a form
            </button>
          </div>
        )}
      </div>
      {error && <p role="alert">{error}</p>}
      {!forms && !error && <p role="status">Loading</p>}
      {forms?.length === 0 && <Empty icon="clipboard-list" title={member ? "No forms yet. Make one to start." : "No forms yet. A member of the team can make one."} />}
      {forms && forms.length > 0 && (
        <ul className="list">
          {forms.map((form) => (
            <li key={form.id}>
              <Link href={`/forms/${form.id}`} className="list-row">
                <span className="min-w-0 flex-1">
                  <span className="block font-medium break-words">{form.title}</span>
                  {form.last_answer && (
                    <span className="block text-xs text-muted">
                      Last answer <Time at={form.last_answer} />
                    </span>
                  )}
                </span>
                <span className="badge">{stateWords(form)}</span>
                <span className="text-muted tabular-nums">{form.answers === 1 ? "1 answer" : `${form.answers} answers`}</span>
              </Link>
            </li>
          ))}
        </ul>
      )}
      <SidePanel title="Make a form" open={making} onClose={() => setMaking(false)}>
        <MakeForm team={team} />
      </SidePanel>
      <SidePanel title="Describe your form" open={describing} onClose={() => setDescribing(false)}>
        <DescribeForm team={team} />
      </SidePanel>
    </section>
  );
}
