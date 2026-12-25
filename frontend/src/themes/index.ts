import { pebble } from "./pebble";
import { ruby } from "./ruby";
import type { WebTheme } from "./types";

export type { WebTheme } from "./types";

export const themes = {
  pebble,
  ruby,
} as const satisfies Record<string, WebTheme>;

export type ThemeName = keyof typeof themes;

export function isThemeName(value: unknown): value is ThemeName {
  return typeof value === "string" && Object.prototype.hasOwnProperty.call(themes, value);
}
