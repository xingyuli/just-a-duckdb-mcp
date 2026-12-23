import { createApp } from "vue";
import App from "./App.vue";
import router from "./router";

async function loadEnvironment() {
  try {
    const response = await fetch("/api/ui-environment");
    if (response.ok) {
      const { environment }: { environment: unknown } = await response.json();
      if (environment === "development" || environment === "live" || environment === "local") {
        return environment;
      }
    }
  } catch {
    // The UI can still render when the environment endpoint is unavailable.
  }
  return "unknown" as const;
}

loadEnvironment().then((environment) => {
  const app = createApp(App, { environment });
  app.use(router);
  app.mount("#app");
});
