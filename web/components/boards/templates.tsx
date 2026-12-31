"use client";

import Link from "next/link";
import { Ask } from "@/components/ask";
import { api, type TeamSummary, type TeamTemplate } from "@/lib/api";

/** The team's templates, each a link to a board made from it. An owner deletes one, after asking. */
export function TeamTemplates({
  team,
  templates,
  busy,
  act,
}: {
  team: TeamSummary;
  templates: TeamTemplate[];
  busy: boolean;
  act: (change: () => Promise<unknown>, done: string) => Promise<void>;
}) {
  return (
    <details className="mt-4">
      <summary className="cursor-pointer">Templates</summary>
      {templates.length === 0 && <p className="mt-2 text-muted">No templates yet.</p>}
      <ul className="mt-2 divide-y divide-border">
        {templates.map((template) => (
          <li key={template.id} className="flex flex-wrap items-center justify-between gap-3 py-2">
            <span className="flex items-center gap-2">
              <Link href={`/boards/${template.id}`} className="link">
                {template.title}
              </Link>
              {template.archived && <span className="text-sm text-muted">Archived</span>}
            </span>
            {team.role === "owner" && (
              <Ask
                label="Delete"
                name={`Delete ${template.title}`}
                question={`Delete the template ${template.title} for good? Boards made from it stay.`}
                yes="Yes, delete"
                no="Keep it"
                disabled={busy}
                onYes={() => act(() => api("DELETE", `/api/boards/${template.id}`), `Deleted ${template.title}.`)}
              />
            )}
          </li>
        ))}
      </ul>
    </details>
  );
}
