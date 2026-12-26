"use client";

import { api, type Board, type Card } from "@/lib/api";
import { personName } from "@/lib/boards";
import { canChange, Part, type Run } from "./card-parts";

/** The team's people, ticked when they are on the card. */
export function People({ board, card, run, busy }: { board: Board; card: Card; run: Run; busy: boolean }) {
  if (!canChange(board)) {
    const names = board.people.filter((person) => card.people_ids.includes(person.user_id)).map(personName);
    return (
      <Part title="People">
        <p>{names.length ? names.join(", ") : "Nobody is on this card."}</p>
      </Part>
    );
  }

  async function tick(userId: string, name: string, adding: boolean) {
    await run(
      () => api(adding ? "POST" : "DELETE", `/api/cards/${card.id}/people/${userId}`),
      adding ? `Added ${name} to the card.` : `Took ${name} off the card.`,
    );
  }

  return (
    <Part title="People">
      <ul className="flex flex-col gap-2">
        {board.people.map((person) => {
          const name = personName(person);
          return (
            <li key={person.user_id}>
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={card.people_ids.includes(person.user_id)}
                  disabled={busy}
                  onChange={(event) => tick(person.user_id, name, event.target.checked)}
                />
                {name}
              </label>
            </li>
          );
        })}
      </ul>
    </Part>
  );
}
