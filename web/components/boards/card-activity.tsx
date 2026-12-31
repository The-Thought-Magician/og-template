import { Time } from "@/components/time";
import type { Board, Card, CardEvent } from "@/lib/api";
import { nameOf, Part } from "./card-parts";

/** The line for one entry of the card's activity, in words a person reads. */
export function sentence(event: CardEvent, board: Board): string {
  const by = nameOf(board, event.user_id, event.by);
  const person = nameOf(board, event.person_id, event.person);
  // The API gives a name for every kind that has one, so the name is never empty where it is used.
  const name = event.name!;
  const says: Record<CardEvent["kind"], string> = {
    card_created: `${by} created the card.`,
    card_moved: `${by} moved this to ${name}.`,
    card_renamed: `${by} renamed the card.`,
    description_changed: `${by} changed the description.`,
    due_changed: `${by} changed the due date.`,
    due_done: `${by} marked the due date done.`,
    due_not_done: `${by} marked the due date not done.`,
    card_archived: `${by} archived the card.`,
    card_restored: `${by} brought the card back.`,
    label_added: `${by} added the label ${name}.`,
    label_removed: `${by} removed the label ${name}.`,
    person_added: `${by} added ${person} to the card.`,
    person_removed: `${by} took ${person} off the card.`,
    checklist_added: `${by} added the checklist ${name}.`,
    comment_added: `${by} commented.`,
    file_added: `${by} attached the file ${name}.`,
    file_removed: `${by} removed the file ${name} from the card.`,
    rule: ruleSentence(name, person),
  };
  return says[event.kind];
}

/** A rule runs in the change that set it off, so the line says what it did, not who made the change. */
function ruleSentence(action: string, person: string): string {
  if (action === "assign") return `A rule added ${person} to the card.`;
  return `A rule ${RULE_DOES[action]}.`;
}

const RULE_DOES: Record<string, string> = {
  move: "moved this",
  label: "added a label",
  unlabel: "removed a label",
  tick: "ticked all its items",
  done: "marked the due date done",
  due_in: "set the due date",
  archive: "archived the card",
};

/** The card's activity, newest first. */
export function Activity({ board, card }: { board: Board; card: Card }) {
  return (
    <Part title="Activity">
      {card.activity.length === 0 ? (
        <p>No activity yet.</p>
      ) : (
        <ol className="flex flex-col gap-2 text-sm">
          {card.activity.map((event) => (
            <li key={event.id}>
              {sentence(event, board)} <Time at={event.created_at} />
            </li>
          ))}
        </ol>
      )}
    </Part>
  );
}
