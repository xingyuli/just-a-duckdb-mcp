import { createRouter, createWebHistory } from "vue-router";
import LoginView from "../views/LoginView.vue";
import ConnectionsView from "../views/ConnectionsView.vue";
import ProjectsView from "../views/ProjectsView.vue";
import TokensView from "../views/TokensView.vue";
import ApprovalsView from "../views/ApprovalsView.vue";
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
      path: "/projects", name: "projects", component: ProjectsView,
      meta: { description: "Record a directory a project token can name." },
    },
    {
      path: "/tokens", name: "tokens", component: TokensView,
      meta: { description: "Create, rename, and revoke general and project tokens." },
    },
    {
      path: "/approvals", name: "approvals", component: ApprovalsView,
      meta: { description: "Review database scripts and Nacos proposals." },
    },
    {
      path: "/scripts", redirect: "/approvals",
      meta: { description: "Open Approvals using the previous Scripts address." },
    },
    {
      path: "/routes", name: "routes", component: RoutesView,
      meta: { description: "Browse the server and Web UI routes." },
    },
  ],
});

export default router;
