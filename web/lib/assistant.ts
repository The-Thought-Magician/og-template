/** What each Google connection lets the assistant do, in plain words. */
export const ALLOWS = {
  mail: "It can read and search your mail, write drafts, and move and label mail. It sends or trashes mail only after you approve.",
  calendar: "It can read your events, and add and change your own. Events with guests, and deletes, happen only after you approve.",
} as const;

const NOTICES = new Map([
  ["mail-connected", { text: "Mail is connected.", alert: false }],
  ["calendar-connected", { text: "Calendar is connected.", alert: false }],
  ["cancelled", { text: "The connection was cancelled. Nothing changed.", alert: false }],
  ["mail-not-ticked", { text: "Mail is not connected. Tick the mail access on Google's page, or the assistant cannot read your mail.", alert: true }],
  ["calendar-not-ticked", { text: "Calendar is not connected. Tick the calendar access on Google's page, or the assistant cannot read your calendar.", alert: true }],
  ["failed", { text: "Google did not connect. Try again.", alert: true }],
]);

export type Notice = { text: string; alert: boolean };

/** The sentence for the result that Google's callback sends back in the address. */
export function googleNotice(outcome: string | null): Notice | undefined {
  return NOTICES.get(outcome ?? "");
}
