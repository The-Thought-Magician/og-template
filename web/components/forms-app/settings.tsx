"use client";

import { useId } from "react";
import { ListEditor } from "@/components/forms-app/list-editor";
import { useSession } from "@/components/session";
import { Talk } from "@/components/talk";
import { colourName, COLOURS } from "@/lib/boards";
import type { BoardColour, FormClosedBy, FormDesign } from "@/lib/api";
import { CLOSED_WORDS, isoTime, localTime } from "@/lib/form-design";

const colours = Object.keys(COLOURS) as BoardColour[];

/** How the form looks, what it says at the end, where it goes and when it takes answers. */
export function Settings({ design, closedBy, busy, onDesign, onOpen }: { design: FormDesign; closedBy: FormClosedBy | null; busy: boolean; onDesign: (design: FormDesign) => void; onOpen: (open: boolean) => void }) {
  const id = useId();
  const { config } = useSession();
  const emailOff = `${id}-email-off`;
  const set = (change: Partial<FormDesign>) => onDesign({ ...design, ...change });
  const field = (name: string) => `${id}-${name}`;

  return (
    <div className="grid max-w-xl gap-8">
      <fieldset className="grid gap-3">
        <legend className="mb-2 text-base font-medium">Look</legend>
        <label htmlFor={field("colour")}>Colour</label>
        <select id={field("colour")} className="input" value={design.colour} disabled={busy} onChange={(event) => set({ colour: event.target.value })}>
          {colours.map((colour) => (
            <option key={colour} value={colour}>
              {colourName(colour)}
            </option>
          ))}
        </select>
        <label htmlFor={field("cover")}>Cover words, shown at the top</label>
        <input id={field("cover")} className="input" maxLength={200} value={design.cover} disabled={busy} onChange={(event) => set({ cover: event.target.value })} />
        <Talk />
        <label htmlFor={field("button")}>Button words</label>
        <input id={field("button")} className="input" maxLength={200} value={design.button} disabled={busy} onChange={(event) => set({ button: event.target.value })} />
        <Talk />
      </fieldset>
      <fieldset className="grid gap-3">
        <legend className="mb-2 text-base font-medium">At the end</legend>
        <label htmlFor={field("end-title")}>Title of the end page</label>
        <input id={field("end-title")} className="input" maxLength={200} value={design.end.title} disabled={busy} onChange={(event) => set({ end: { ...design.end, title: event.target.value } })} />
        <Talk />
        <label htmlFor={field("end-text")}>Text of the end page</label>
        <textarea id={field("end-text")} className="input" rows={2} maxLength={2000} value={design.end.text} disabled={busy} onChange={(event) => set({ end: { ...design.end, text: event.target.value } })} />
        <Talk />
        <label htmlFor={field("go-to")}>Address to go to after the end page (https only)</label>
        <input id={field("go-to")} type="url" className="input" maxLength={2000} value={design.go_to ?? ""} disabled={busy} onChange={(event) => set({ go_to: event.target.value === "" ? null : event.target.value })} />
      </fieldset>
      <fieldset className="grid gap-3">
        <legend className="mb-2 text-base font-medium">Answers</legend>
        <label htmlFor={field("opens")}>Opens at (empty: at once)</label>
        <input id={field("opens")} type="datetime-local" className="input" value={localTime(design.opens_at)} disabled={busy} onChange={(event) => set({ opens_at: isoTime(event.target.value) })} />
        <label htmlFor={field("closes")}>Closes at (empty: never by the clock)</label>
        <input id={field("closes")} type="datetime-local" className="input" value={localTime(design.closes_at)} disabled={busy} onChange={(event) => set({ closes_at: isoTime(event.target.value) })} />
        <label htmlFor={field("most")}>Most answers (empty: no limit)</label>
        <input
          id={field("most")}
          type="number"
          min={1}
          max={1000000}
          className="input"
          value={design.most_answers ?? ""}
          disabled={busy}
          onChange={(event) => set({ most_answers: event.target.value === "" ? null : Number(event.target.value) })}
        />
        <label htmlFor={field("closed")}>What a visitor reads when the form is closed</label>
        <textarea id={field("closed")} className="input" rows={2} maxLength={2000} value={design.closed_text} disabled={busy} onChange={(event) => set({ closed_text: event.target.value })} />
        <Talk />
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={design.one_answer_an_email} disabled={busy || !config.email} aria-describedby={config.email ? undefined : emailOff} onChange={(event) => set({ one_answer_an_email: event.target.checked })} />
          One answer an email: each address may answer once, after it confirms by email. Needs an email question.
        </label>
        {!config.email && (
          <p id={emailOff} className="text-sm text-muted">
            Email is off here, so this cannot be used.
          </p>
        )}
      </fieldset>
      <fieldset className="grid gap-3">
        <legend className="mb-2 text-base font-medium">Quiz</legend>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={design.quiz} disabled={busy} onChange={(event) => set({ quiz: event.target.checked, quiz_answers: event.target.checked ? design.quiz_answers : false })} />
          This form is a quiz: each right answer scores a point
        </label>
        <label className="flex items-center gap-2">
          <input type="checkbox" checked={design.quiz_answers} disabled={busy || !design.quiz} onChange={(event) => set({ quiz_answers: event.target.checked })} />
          Show the right answers after sending
        </label>
      </fieldset>
      <fieldset className="grid gap-3">
        <legend className="mb-2 text-base font-medium">Opening by hand</legend>
        <p>{closedBy ? CLOSED_WORDS[closedBy] : "Open"}</p>
        <div>
          <button type="button" className="button" disabled={busy} onClick={() => onOpen(closedBy !== null)}>
            {closedBy ? "Open the form" : "Close the form"}
          </button>
        </div>
      </fieldset>
      <ListEditor
        legend="Sites that may show the form in a frame (https only)"
        word="Site"
        items={design.embed_sites}
        text={(site) => site}
        rename={(_, name) => name}
        add={() => "https://"}
        max={20}
        onChange={(embed_sites) => set({ embed_sites })}
      />
    </div>
  );
}
