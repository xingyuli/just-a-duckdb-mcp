import { createApp } from "vue";
import App from "./App.vue";
import router from "./router";
import { isThemeName, type ThemeName } from "./themes";

async function loadTheme(): Promise<{ theme: ThemeName | null; profile: string | null }> {
  try {
    const response = await fetch("/api/theme");
    if (response.ok) {
      const body: { theme?: unknown; profile?: unknown } = await response.json();
      if (isThemeName(body.theme) && typeof body.profile === "string" && body.profile !== "") {
        return { theme: body.theme, profile: body.profile };
      }
    }
  } catch {
    // The UI can still render when the theme endpoint is unavailable.
  }
  return { theme: null, profile: null };
}

loadTheme().then(({ theme, profile }) => {
  const app = createApp(App, { theme, profile });
  app.use(router);
  app.mount("#app");
});
