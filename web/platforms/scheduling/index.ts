/** Booking a time. A platform file has PLATFORM, sites and `connect(settings): Scheduling`. */
import type { Shown } from "../platform";

export type Scheduling = {
  /** `id` is the path of the booking page at the vendor. */
  show(id: string, title: string): Shown;
};

/** Each part of a path, safe to put in an address. */
export const path = (id: string) => id.split("/").map(encodeURIComponent).join("/");
