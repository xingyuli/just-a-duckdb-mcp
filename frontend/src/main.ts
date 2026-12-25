import { createApp } from "vue";
import App from "./App.vue";
import router from "./router";

type ThemeName = "lavender" | "navy";

async function loadTheme(): Promise<{ theme: ThemeName | null; profile: string | null }> {
  try {
    const response = await fetch("/api/theme");
    if (response.ok) {
      const body: { theme?: unknown; profile?: unknown } = await response.json();
      if (
        (body.theme === "lavender" || body.theme === "navy") &&
        typeof body.profile === "string" &&
        body.profile !== ""
      ) {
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
