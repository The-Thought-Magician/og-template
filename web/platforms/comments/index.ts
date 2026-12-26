/** Comments. A platform file has PLATFORM, sites and `connect(settings): Comments`. */
import type { Shown } from "../platform";

export type Comments = {
  /** `id` names the page or thing that the comments are about. */
  show(id: string, title: string): Shown;
};
