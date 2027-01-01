import type { IconName } from "@/components/icon";
import type { BoardColour } from "@/lib/api";

// The icon of each category the people start with, by its name in lower case. Any other name gets the tag.
const ICON_BY_NAME: Record<string, IconName> = {
  food: "utensils",
  home: "house",
  transport: "bus",
  health: "heart-pulse",
  fun: "party-popper",
  work: "briefcase",
  income: "banknote",
  others: "tag",
};

/** The icon for a category, by its name. */
export function categoryIcon(title: string): IconName {
  return ICON_BY_NAME[title.trim().toLowerCase()] ?? "tag";
}

// Whole class names, so that Tailwind finds them. The tile is the colour at low strength: Tailwind writes the "/15" as a color-mix.
export const TILE: Record<BoardColour, string> = {
  blue: "bg-blue-500/15 text-blue-700 dark:text-blue-300",
  green: "bg-green-500/15 text-green-700 dark:text-green-300",
  yellow: "bg-yellow-500/15 text-yellow-700 dark:text-yellow-300",
  orange: "bg-orange-500/15 text-orange-700 dark:text-orange-300",
  red: "bg-red-500/15 text-red-700 dark:text-red-300",
  purple: "bg-purple-500/15 text-purple-700 dark:text-purple-300",
  pink: "bg-pink-500/15 text-pink-700 dark:text-pink-300",
  grey: "bg-gray-500/15 text-gray-700 dark:text-gray-300",
};
