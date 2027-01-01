"use client";

import { Ask } from "@/components/ask";
import { api, type Board, type Card, type CardLink } from "@/lib/api";
import { canChange, Part, type Run } from "./card-parts";

/** The address as a link target, only when it is http or https. Anything else is shown as text. */
export function safeHref(url: string): string | null {
  try {
    const { protocol } = new URL(url);
    return protocol === "http:" || protocol === "https:" ? url : null;
  } catch {
    return null;
  }
}

/** The links of a card. A member deletes one, after asking. */
export function Links({ board, card, run, busy }: { board: Board; card: Card; run: Run; busy: boolean }) {
  return (
    <Part title="Links">
      <ul className="flex flex-col gap-4">
        {card.links.map((link) => (
          <LinkRow key={link.id} board={board} link={link} run={run} busy={busy} />
        ))}
      </ul>
    </Part>
  );
}

/** A link's name, which opens its address in a new tab when that is http or https, and its address under a different name. */
export function Address({ link }: { link: { name: string; url: string } }) {
  const href = safeHref(link.url);
  return (
    <div className="min-w-0 break-words">
      {href ? (
        <a href={href} target="_blank" rel="noopener noreferrer" className="link">
          {link.name}
        </a>
      ) : (
        <span>{link.name}</span>
      )}
      {link.name !== link.url && <p className="break-all text-sm text-muted">{link.url}</p>}
    </div>
  );
}

function LinkRow({ board, link, run, busy }: { board: Board; link: CardLink; run: Run; busy: boolean }) {
  return (
    <li className="flex flex-wrap items-start justify-between gap-3">
      <Address link={link} />
      {canChange(board) && (
        <Ask
          plain
          label="Delete"
          name={`Delete the link ${link.name}`}
          question={`Delete the link ${link.name}? This cannot be undone.`}
          yes="Yes, delete"
          no="Keep it"
          disabled={busy}
          onYes={() => run(() => api("DELETE", `/api/links/${link.id}`), "Deleted the link.")}
        />
      )}
    </li>
  );
}
