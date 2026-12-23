<script setup lang="ts">
import { computed, h, onMounted, ref } from "vue";
import { RouterLink, useRouter } from "vue-router";
import {
  NDataTable,
  NLayout,
  NLayoutContent,
  NLayoutHeader,
  NSpin,
  useMessage,
  type DataTableColumns,
} from "naive-ui";

interface RouteEntry {
  path: string;
  methods: string[];
  kind: "HTTP" | "Mount" | "Page";
  description?: string;
}

type ApiPaths = Record<string, Record<string, { description?: string; summary?: string }>>;
type RouteSection = "mcp" | "pages" | "api" | "docs" | "server";

const sectionColumns: { key: RouteSection; title: string }[][] = [
  [
    { key: "mcp", title: "MCP" },
    { key: "pages", title: "Web UI" },
    { key: "docs", title: "API documentation" },
    { key: "server", title: "Server routing" },
  ],
  [{ key: "api", title: "HTTP API" }],
];
const methodOrder = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"];
const mcpMethods: Record<string, string> = {
  GET: "Open the server-to-client event stream.",
  HEAD: "Unsupported by the MCP transport.",
  POST: "Send MCP messages, including initialization and tool calls.",
  DELETE: "Close the MCP session identified by its session ID.",
};
const serverDescriptions: Record<string, string> = {
  "/": "Serve the Web UI entry point.",
  "/assets/{path:path}": "Serve the built frontend's static assets.",
  "/{full_path:path}": "Serve the Web UI for browser navigation and deep links.",
  "/docs": "Open the interactive Swagger API reference.",
  "/docs/oauth2-redirect": "Handle the OAuth callback for Swagger UI.",
  "/openapi.json": "Return the machine-readable HTTP API specification.",
  "/redoc": "Open the ReDoc API reference.",
};

const router = useRouter();
const message = useMessage();
const routes = ref<RouteEntry[]>([]);
const apiPaths = ref<ApiPaths>({});
const loading = ref(false);

function routeSection(route: RouteEntry): RouteSection {
  if (route.kind === "Page") return "pages";
  if (route.path === "/mcp") return "mcp";
  if (route.path === "/api" || route.path.startsWith("/api/")) return "api";
  if (["/docs", "/redoc", "/openapi.json"].includes(route.path) || route.path.startsWith("/docs/")) {
    return "docs";
  }
  return "server";
}

const groupedRoutes = computed(() => {
  const groups: Record<RouteSection, RouteEntry[]> = {
    mcp: [], pages: [], api: [], docs: [], server: [],
  };
  for (const route of routes.value) {
    groups[routeSection(route)].push(route);
  }
  return groups;
});

function describeRoute(route: RouteEntry) {
  const routeDescription = route.description ?? serverDescriptions[route.path];
  const fallback = "No description available.";
  if (!route.methods.length) return [{ methods: [], description: routeDescription ?? fallback }];

  const known = methodOrder.filter((method) => route.methods.includes(method));
  const others = route.methods.filter((method) => !methodOrder.includes(method));
  const descriptions = new Map<string, string[]>();
  for (const method of [...known, ...others]) {
    const operation = apiPaths.value[route.path]?.[method.toLowerCase()];
    const summary = operation?.description?.split(/(?<=[.!?])\s/)[0]?.trim();
    const description = route.path === "/mcp"
      ? mcpMethods[method] ?? fallback
      : routeDescription ?? (summary || operation?.summary || fallback);
    const methods = descriptions.get(description) ?? [];
    methods.push(method);
    descriptions.set(description, methods);
  }
  return Array.from(descriptions, ([description, methods]) => ({ description, methods }));
}

const columns: DataTableColumns<RouteEntry> = [
  {
    title: "Path",
    key: "path",
    width: "42%",
    render: (route) =>
      route.kind === "Page"
        ? h(RouterLink, { to: route.path }, { default: () => h("code", route.path) })
        : h("code", route.path),
  },
  {
    title: "What it does",
    key: "description",
    render: (route) =>
      h("ul", { class: "route-actions" }, describeRoute(route).map(({ methods, description }) =>
        h("li", [
          methods.length ? h("code", { class: "route-methods" }, methods.join(", ")) : null,
          description,
        ]),
      )),
  },
];

async function loadRoutes() {
  loading.value = true;
  try {
    const response = await fetch("/api/routes");
    if (response.status === 401) {
      await router.push("/login");
      return;
    }
    if (!response.ok) throw new Error("Route inventory unavailable");

    const serverRoutes: RouteEntry[] = await response.json();
    const pages: RouteEntry[] = router.getRoutes().map(({ path, meta }) => ({
      path,
      methods: [],
      kind: "Page",
      description: typeof meta.description === "string" ? meta.description : undefined,
    }));
    routes.value = [...serverRoutes, ...pages].sort((a, b) => a.path.localeCompare(b.path));

    const schema = await fetch("/openapi.json").catch(() => null);
    if (schema?.ok) {
      const document = await schema.json().catch(() => null);
      apiPaths.value = document?.paths ?? {};
    }
  } catch {
    message.error("Could not load routes. Refresh the page to retry.");
  } finally {
    loading.value = false;
  }
}

onMounted(loadRoutes);
</script>

<template>
  <NLayout>
    <NLayoutHeader bordered style="padding: 16px 24px">
      <span style="font-size: 18px; font-weight: 600">DuckDB MCP — Routes</span>
    </NLayoutHeader>
    <NLayoutContent style="padding: 24px; max-width: 1200px; margin: 0 auto">
      <NSpin :show="loading">
        <div class="routes-grid">
          <div v-for="(sections, index) in sectionColumns" :key="index" class="routes-column">
            <template v-for="section in sections" :key="section.key">
              <section v-if="groupedRoutes[section.key].length" :aria-labelledby="`routes-${section.key}`">
                <h2 :id="`routes-${section.key}`">{{ section.title }}</h2>
                <NDataTable
                  size="small"
                  :columns="columns"
                  :data="groupedRoutes[section.key]"
                  :row-key="(route: RouteEntry) => route.path"
                />
              </section>
            </template>
          </div>
        </div>
      </NSpin>
    </NLayoutContent>
  </NLayout>
</template>

<style scoped>
.routes-grid {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(0, 3fr);
  gap: 24px;
  min-height: 120px;
}

.routes-column {
  display: grid;
  align-content: start;
  gap: 20px;
}

.routes-column h2 {
  margin: 0 0 8px;
  font-size: 16px;
  font-weight: 600;
}

.routes-column :deep(code) {
  overflow-wrap: anywhere;
}

.routes-column :deep(a) {
  color: #167443;
}

.routes-column :deep(.route-actions) {
  display: grid;
  gap: 4px;
  margin: 0;
  padding: 0;
  list-style: none;
}

.routes-column :deep(.route-methods) {
  margin-right: 8px;
  color: #167443;
  font-size: 12px;
  font-weight: 600;
}

@media (max-width: 850px) {
  .routes-grid {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
