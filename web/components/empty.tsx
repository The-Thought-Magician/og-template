import { Icon, type IconName } from "./icon";

/** What a list shows when it holds nothing: what would be here, and the button that makes the first one. */
export function Empty({ icon, title, children }: { icon: IconName; title: string; children?: React.ReactNode }) {
  return (
    <div className="flex flex-col items-start gap-3 rounded-lg border border-dashed border-border p-6 text-sm">
      <Icon name={icon} className="size-5 text-muted" />
      <p>{title}</p>
      {children}
    </div>
  );
}
