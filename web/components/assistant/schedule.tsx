import type { CalendarEvent, Reminder } from "@/lib/api";
import { Time } from "../time";
import type { Act } from "./act";
import { DeleteButton } from "./delete-button";

const ROW = "flex flex-wrap items-center justify-between gap-3 py-3";

export function Schedule({ reminders, events, busy, act }: { reminders: Reminder[]; events: CalendarEvent[]; busy: boolean; act: Act }) {
  return (
    <>
      <section aria-labelledby="reminders" className="mt-10">
        <h2 id="reminders">Reminders</h2>
        {reminders.length === 0 && <p className="mt-2 text-muted">No reminders. Ask for one in the chat.</p>}
        <ul className="mt-2 divide-y divide-border">
          {reminders.map((reminder) => (
            <li key={reminder.id} className={ROW}>
              <div className="min-w-0">
                <p>{reminder.text}</p>
                <p className="text-sm text-muted">
                  <Time at={reminder.due_at} />
                  {reminder.repeat !== "once" && `, repeats ${reminder.repeat}`}
                  {reminder.ask_ai && ", the assistant runs this"}
                </p>
              </div>
              <DeleteButton what={reminder.text} busy={busy} onDelete={() => act(`reminders/${reminder.id}/delete`)} />
            </li>
          ))}
        </ul>
      </section>
      <section aria-labelledby="calendar" className="mt-10">
        <h2 id="calendar">Calendar</h2>
        {events.length === 0 && <p className="mt-2 text-muted">No events.</p>}
        <ul className="mt-2 divide-y divide-border">
          {events.map((event) => (
            <li key={event.id} className={ROW}>
              <div className="min-w-0">
                <p>{event.title}</p>
                <p className="text-sm text-muted">
                  <Time at={event.starts_at} />
                  {event.ends_at && (
                    <>
                      {" to "}
                      <Time at={event.ends_at} />
                    </>
                  )}
                </p>
                {event.details && <p className="whitespace-pre-wrap text-sm">{event.details}</p>}
              </div>
              <DeleteButton what={event.title} busy={busy} onDelete={() => act(`events/${event.id}/delete`)} />
            </li>
          ))}
        </ul>
      </section>
    </>
  );
}
