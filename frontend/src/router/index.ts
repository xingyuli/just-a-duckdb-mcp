import { createRouter, createWebHistory } from "vue-router";
import LoginView from "../views/LoginView.vue";
import ConnectionsView from "../views/ConnectionsView.vue";
import TokensView from "../views/TokensView.vue";
import ScriptsView from "../views/ScriptsView.vue";
import RoutesView from "../views/RoutesView.vue";

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/", redirect: "/login", meta: { description: "Redirect to the sign-in page." } },
    {
      path: "/login", name: "login", component: LoginView,
      meta: { description: "Sign in to the Web UI." },
    },
    {
      path: "/connections", name: "connections", component: ConnectionsView,
      meta: { description: "Manage and test database connections." },
    },
    {
      path: "/tokens", name: "tokens", component: TokensView,
      meta: { description: "Create, rename, and revoke MCP tokens." },
    },
    {
      path: "/scripts", name: "scripts", component: ScriptsView,
      meta: { description: "Review and approve SQL scripts." },
    },
    {
      path: "/routes", name: "routes", component: RoutesView,
      meta: { description: "Browse the server and Web UI routes." },
    },
  ],
});

export default router;
