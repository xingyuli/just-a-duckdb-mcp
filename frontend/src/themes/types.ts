import type { GlobalThemeOverrides } from "naive-ui";

export interface ThemeHeader {
  background: string;
  text: string;
  labelBackground: string;
  labelText: string;
}

export interface WebTheme {
  overrides: GlobalThemeOverrides;
  header: ThemeHeader;
}
