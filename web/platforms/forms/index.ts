/** Forms. A platform file has PLATFORM, sites and `connect(settings): Forms`. */
import type { Shown } from "../platform";

export type Forms = {
  /** `id` is the vendor's id of one form. */
  show(id: string, title: string): Shown;
};
