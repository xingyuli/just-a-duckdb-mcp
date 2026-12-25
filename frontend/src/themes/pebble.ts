import type { WebTheme } from "./types";

const wash = "#e4e6ea";
const ink = "#3e434a";

export const pebble: WebTheme = {
  overrides: {
    common: {
      bodyColor: wash,
      primaryColor: ink,
      primaryColorHover: "#2c3138",
      primaryColorPressed: "#23272d",
      primaryColorSuppl: "#5b616b",
      borderRadius: "8px",
    },
    Layout: {
      color: wash,
      colorEmbedded: wash,
      headerColor: wash,
      textColor: "#1c2128",
    },
    Card: { borderRadius: "16px" },
  },
  header: {
    background: wash,
    text: "#1c2128",
    labelBackground: ink,
    labelText: "#ffffff",
  },
};
