/**
 * The page a person answers a form on: the whole screen, with the words and the one control in the middle.
 * It is the same frame for every state of the form, so the page does not jump between them.
 */
export function Frame({ children }: { children: React.ReactNode }) {
  return <div className="mx-auto flex min-h-dvh w-full max-w-2xl flex-col justify-center gap-6 px-4 py-10">{children}</div>;
}
