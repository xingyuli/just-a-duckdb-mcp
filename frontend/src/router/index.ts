import { createRouter, createWebHistory } from "vue-router";
import LoginView from "../views/LoginView.vue";
import ConnectionsView from "../views/ConnectionsView.vue";
import TokensView from "../views/TokensView.vue";
import ScriptsView from "../views/ScriptsView.vue";

const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: "/", redirect: "/login" },
    { path: "/login", name: "login", component: LoginView },
    { path: "/connections", name: "connections", component: ConnectionsView },
    { path: "/tokens", name: "tokens", component: TokensView },
    { path: "/scripts", name: "scripts", component: ScriptsView },
  ],
});

export default router;