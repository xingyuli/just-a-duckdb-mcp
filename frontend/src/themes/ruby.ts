import type { WebTheme } from "./types";

const wash = "#f3e4e4";
const ink = "#c4232c";

export const ruby: WebTheme = {
  overrides: {
    common: {
      bodyColor: wash,
      primaryColor: ink,
      primaryColorHover: "#a61d25",
      primaryColorPressed: "#861820",
      primaryColorSuppl: "#d14b53",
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
