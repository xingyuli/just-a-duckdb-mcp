<script setup lang="ts">
import { computed, h, onMounted, onUnmounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import {
  NButton,
  NCard,
  NDataTable,
  NForm,
  NFormItem,
  NInput,
  NInputNumber,
  NLayout,
  NLayoutContent,
  NModal,
  NSelect,
  NSpace,
  NSwitch,
  NTag,
  useMessage,
  type DataTableColumns,
} from "naive-ui";

interface ConnectionBase {
  id: string;
  name: string;
  username: string;
  password_env: string;
  readonly: boolean;
  prod: boolean;
  created_at: string;
}

interface DatabaseConnection extends ConnectionBase {
  connection_type: "mysql" | "database";
  host: string;
  port: number | null;
  allowed_databases: string[];
  default_schema: string;
}

interface NacosConnection extends ConnectionBase {
  connection_type: "nacos";
  endpoint: string;
  allowed_namespaces: NacosNamespace[];
}

type Connection = DatabaseConnection | NacosConnection;

interface NacosNamespace {
  namespace_id: string;
  namespace_name: string;
}

interface NamespaceRow extends NacosNamespace {
  unavailable: boolean;
}

interface DatabaseDraft {
  name: string;
  isDefault: boolean;
}

const router = useRouter();
const message = useMessage();

const connections = ref<Connection[]>([]);
const loading = ref(false);
const savingId = ref<string | null>(null);
const narrowViewport = window.matchMedia("(max-width: 600px)");
const narrowTable = ref(narrowViewport.matches);

function updateTableLayout({ matches }: MediaQueryListEvent) {
  narrowTable.value = matches;
}

const showModal = ref(false);
const saving = ref(false);
const testing = ref(false);
const editingId = ref<string | null>(null);

const form = ref({
  connectionType: "database" as "database" | "nacos",
  name: "",
  endpoint: "",
  host: "",
  port: null as number | null,
  username: "",
  passwordEnv: "",
  readonly: false,
  prod: false,
});
const databases = ref<DatabaseDraft[]>([{ name: "", isDefault: true }]);
const savedEndpoint = ref("");
const savedNamespaces = ref<NacosNamespace[]>([]);
const availableNamespaces = ref<NacosNamespace[] | null>(null);
const selectedNamespaceIds = ref<string[]>([]);
const loadingNamespaces = ref(false);
let namespaceLookup = 0;

const connectionTypes = [
  { label: "Database (MySQL)", value: "database" },
  { label: "Nacos", value: "nacos" },
];
const isNacos = computed(() => form.value.connectionType === "nacos");
const draftEndpoint = computed(() => form.value.endpoint.trim().replace(/\/+$/, ""));
const isSavedEndpoint = computed(
  () => editingId.value !== null && draftEndpoint.value === savedEndpoint.value,
);

watch(
  [
    showModal,
    () => form.value.connectionType,
    draftEndpoint,
    () => form.value.username.trim(),
    () => form.value.passwordEnv.trim(),
  ],
  ([, , endpoint], [, , previousEndpoint]) => {
    namespaceLookup += 1;
    loadingNamespaces.value = false;
    availableNamespaces.value = null;
    if (endpoint !== previousEndpoint) {
      selectedNamespaceIds.value = isSavedEndpoint.value
        ? savedNamespaces.value.map((row) => row.namespace_id)
        : [];
    }
  },
  { flush: "sync" },
);

const namespaceRows = computed<NamespaceRow[]>(() => {
  const rows = new Map<string, NamespaceRow>();
  if (isSavedEndpoint.value) {
    for (const namespace of savedNamespaces.value) {
      rows.set(namespace.namespace_id, {
        ...namespace,
        unavailable: availableNamespaces.value !== null,
      });
    }
  }
  for (const namespace of availableNamespaces.value ?? []) {
    rows.set(namespace.namespace_id, { ...namespace, unavailable: false });
  }
  return [...rows.values()];
});

const namespaceColumns: DataTableColumns<NamespaceRow> = [
  {
    type: "selection",
    disabled: (row) =>
      availableNamespaces.value === null ||
      (row.unavailable && !selectedNamespaceIds.value.includes(row.namespace_id)),
  },
  {
    title: "Name",
    key: "namespace_name",
    render: (row) =>
      row.unavailable
        ? h(NSpace, { align: "center" }, () => [
            row.namespace_name,
            h(NTag, { size: "small", type: "warning" }, () => "Unavailable"),
          ])
        : row.namespace_name,
  },
  { title: "Namespace ID", key: "namespace_id", ellipsis: { tooltip: true } },
];

function compareNames(a: string, b: string): number {
  if (a < b) return -1;
  if (a > b) return 1;
  return 0;
}

function goToLogin() {
  router.push("/login");
}

async function loadConnections() {
  loading.value = true;
  try {
    const resp = await fetch("/api/connections");
    if (resp.status === 401) {
      goToLogin();
      return;
    }
    if (!resp.ok) {
      message.error("Failed to load connections");
      return;
    }
    connections.value = await resp.json();
  } catch {
    message.error("Failed to load connections — is the server running?");
  } finally {
    loading.value = false;
  }
}

onMounted(() => {
  narrowViewport.addEventListener("change", updateTableLayout);
  void loadConnections();
});
onUnmounted(() => narrowViewport.removeEventListener("change", updateTableLayout));

function openCreate() {
  editingId.value = null;
  savedEndpoint.value = "";
  savedNamespaces.value = [];
  selectedNamespaceIds.value = [];
  form.value = {
    connectionType: "database",
    name: "",
    endpoint: "",
    host: "",
    port: null,
    username: "",
    passwordEnv: "",
    readonly: false,
    prod: false,
  };
  databases.value = [{ name: "", isDefault: true }];
  showModal.value = true;
}

function openEdit(conn: Connection) {
  const nacos = conn.connection_type === "nacos";
  editingId.value = conn.id;
  savedEndpoint.value = nacos ? conn.endpoint : "";
  savedNamespaces.value = nacos ? conn.allowed_namespaces : [];
  form.value = {
    connectionType: nacos ? "nacos" : "database",
    name: conn.name,
    endpoint: nacos ? conn.endpoint : "",
    host: nacos ? "" : conn.host,
    port: nacos ? null : conn.port,
    username: conn.username,
    passwordEnv: conn.password_env,
    readonly: conn.readonly,
    prod: conn.prod,
  };
  databases.value = nacos
    ? [{ name: "", isDefault: true }]
    : conn.allowed_databases.map((name) => ({
        name,
        isDefault: name === conn.default_schema,
      }));
  if (databases.value.length === 0) {
    databases.value = [{ name: "", isDefault: true }];
  }
  selectedNamespaceIds.value = savedNamespaces.value.map((row) => row.namespace_id);
  showModal.value = true;
  if (nacos) void loadNamespaceOptions();
}

function addDatabase() {
  databases.value = [...databases.value, { name: "", isDefault: false }];
}

function setDefault(index: number) {
  databases.value = databases.value.map((row, i) => ({
    ...row,
    isDefault: i === index,
  }));
}

function onDefaultToggle(index: number, on: boolean) {
  if (on) setDefault(index);
}

function removeDatabase(index: number) {
  const removed = databases.value[index];
  const next = databases.value.filter((_, i) => i !== index);
  if (next.length === 0) {
    databases.value = [{ name: "", isDefault: true }];
    return;
  }
  if (!removed.isDefault) {
    databases.value = next;
    return;
  }
  const named = next.filter((row) => row.name.trim().length > 0);
  const pool = named.length > 0 ? named : next;
  const winner = [...pool].sort((a, b) =>
    compareNames(a.name.trim(), b.name.trim()),
  )[0];
  databases.value = next.map((row) => ({
    ...row,
    isDefault: row === winner,
  }));
}

function onDatabaseBlur() {
  databases.value = databases.value
    .map((row) => ({ name: row.name.trim(), isDefault: row.isDefault }))
    .sort((a, b) => compareNames(a.name, b.name));
}

function preparedDatabases():
  | { names: string[]; defaultSchema: string }
  | { error: string } {
  const named = databases.value
    .map((row) => ({ name: row.name.trim(), isDefault: row.isDefault }))
    .filter((row) => row.name.length > 0);
  if (named.length === 0) {
    return { error: "At least one allowed database is required." };
  }
  const seen = new Set<string>();
  for (const row of named) {
    if (seen.has(row.name)) {
      return { error: `Allowed database '${row.name}' is repeated.` };
    }
    seen.add(row.name);
  }
  const marked = named.filter((row) => row.isDefault);
  const defaultSchema =
    marked.length === 1
      ? marked[0].name
      : [...named].sort((a, b) => compareNames(a.name, b.name))[0].name;
  return { names: named.map((row) => row.name), defaultSchema };
}

function errorDetail(body: unknown, fallback: string): string {
  if (
    body &&
    typeof body === "object" &&
    "detail" in body &&
    typeof body.detail === "string"
  ) {
    return body.detail;
  }
  return fallback;
}

async function handleSave() {
  const payload: Record<string, unknown> = {
    name: form.value.name,
    readonly: form.value.readonly,
    prod: form.value.prod,
    username: form.value.username,
    password_env: form.value.passwordEnv,
  };
  if (isNacos.value) {
    if (!isSavedEndpoint.value && availableNamespaces.value === null) {
      message.error("Load the allowed namespaces for this endpoint first.");
      return;
    }
    payload.connection_type = "nacos";
    payload.endpoint = form.value.endpoint;
    if (availableNamespaces.value !== null) {
      payload.namespace_ids = selectedNamespaceIds.value;
    }
  } else {
    const prepared = preparedDatabases();
    if ("error" in prepared) {
      message.error(prepared.error);
      return;
    }
    Object.assign(payload, {
      host: form.value.host,
      allowed_databases: prepared.names,
      default_schema: prepared.defaultSchema,
    });
    if (form.value.port !== null) {
      payload.port = form.value.port;
    }
  }

  saving.value = true;
  try {
    const isEdit = editingId.value !== null;
    const url = isEdit
      ? `/api/connections/${editingId.value}`
      : "/api/connections";
    const resp = await fetch(url, {
      method: isEdit ? "PATCH" : "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    if (resp.status === 401) {
      goToLogin();
      return;
    }
    if (!resp.ok) {
      let detail = "Save failed";
      try {
        detail = errorDetail(await resp.json(), detail);
      } catch {
        // keep the fallback message
      }
      message.error(detail);
      return;
    }

    message.success(isEdit ? "Connection updated" : "Connection created");
    showModal.value = false;
    await loadConnections();
  } catch {
    message.error("Save failed — is the server running?");
  } finally {
    saving.value = false;
  }
}

async function discoverNamespaces({ endpoint, username, password_env }: {
  endpoint: string;
  username: string;
  password_env: string;
}): Promise<NacosNamespace[] | null> {
  const resp = await fetch("/api/connections/nacos/namespaces", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ endpoint, username, password_env }),
  });
  if (resp.status === 401) {
    goToLogin();
    return null;
  }
  const body = await resp.json();
  if (!resp.ok) {
    throw new Error(errorDetail(body, "Could not load Nacos namespaces"));
  }
  return body;
}

async function loadNamespaceOptions() {
  const lookup = ++namespaceLookup;
  loadingNamespaces.value = true;
  try {
    const namespaces = await discoverNamespaces({
      endpoint: form.value.endpoint,
      username: form.value.username,
      password_env: form.value.passwordEnv,
    });
    if (lookup !== namespaceLookup || namespaces === null) return;

    availableNamespaces.value = namespaces;
    const shown = new Set(namespaceRows.value.map((row) => row.namespace_id));
    selectedNamespaceIds.value = selectedNamespaceIds.value.filter((id) => shown.has(id));
  } catch (error) {
    if (lookup === namespaceLookup) {
      message.error(error instanceof Error ? error.message : "Could not load Nacos namespaces");
    }
  } finally {
    if (lookup === namespaceLookup) loadingNamespaces.value = false;
  }
}

async function handleTest() {
  if (isNacos.value) {
    testing.value = true;
    try {
      await testNacosConnection({
        endpoint: form.value.endpoint,
        username: form.value.username,
        password_env: form.value.passwordEnv,
      });
    } finally {
      testing.value = false;
    }
    return;
  }
  const prepared = preparedDatabases();
  if ("error" in prepared) {
    message.error(prepared.error);
    return;
  }

  testing.value = true;
  try {
    const payload: Record<string, unknown> = {
      name: form.value.name || "_test",
      host: form.value.host,
      username: form.value.username,
      password_env: form.value.passwordEnv,
      allowed_databases: prepared.names,
      default_schema: prepared.defaultSchema,
      readonly: form.value.readonly,
      prod: form.value.prod,
    };
    if (form.value.port !== null) {
      payload.port = form.value.port;
    }

    const resp = await fetch("/api/connections/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });

    if (resp.status === 401) {
      goToLogin();
      return;
    }
    const body = await resp.json();
    if (resp.ok) {
      message.success("Connection successful");
    } else {
      message.error(errorDetail(body, "Connection failed"));
    }
  } catch {
    message.error("Test failed — is the server running?");
  } finally {
    testing.value = false;
  }
}

async function setRowDefault(conn: DatabaseConnection, name: string) {
  if (name === conn.default_schema || savingId.value !== null) return;
  const previous = conn.default_schema;
  conn.default_schema = name;
  savingId.value = conn.id;
  try {
    const resp = await fetch(`/api/connections/${conn.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ default_schema: name }),
    });
    if (resp.status === 401) {
      conn.default_schema = previous;
      goToLogin();
      return;
    }
    if (!resp.ok) {
      conn.default_schema = previous;
      let detail = "Save failed";
      try {
        detail = errorDetail(await resp.json(), detail);
      } catch {
        // keep the fallback message
      }
      message.error(detail);
      return;
    }
    await loadConnections();
  } catch {
    conn.default_schema = previous;
    message.error("Save failed — is the server running?");
  } finally {
    savingId.value = null;
  }
}

function connectionAddress(connection: Connection): string {
  if (connection.connection_type === "nacos") return connection.endpoint;

  const { host, port } = connection;
  if (!host || port === null) return host;

  const addressHost = host.includes(":") && !host.startsWith("[") ? `[${host}]` : host;
  return `${addressHost}:${port}`;
}

const columns = computed<DataTableColumns<Connection>>(() => [
  { title: "Name", key: "name", width: 180, ellipsis: { tooltip: true } },
  {
    title: "Type",
    key: "connection_type",
    width: 90,
    render: (row) => row.connection_type === "nacos" ? "Nacos" : "MySQL",
  },
  {
    title: "Address",
    key: "address",
    width: narrowTable.value ? 220 : 340,
    className: "connection-address",
    render: connectionAddress,
  },
  { title: "Username", key: "username", width: 150, ellipsis: { tooltip: true } },
  {
    title: "Password env",
    key: "password_env",
    width: 280,
    ellipsis: { tooltip: true },
  },
  {
    title: "Allowed resources",
    key: "resources",
    minWidth: 480,
    render: (row) =>
      row.connection_type === "nacos"
        ? h(NSpace, { size: "small" }, () =>
            row.allowed_namespaces.map((namespace) =>
              h(
                NTag,
                { title: namespace.namespace_id, size: "small", bordered: false },
                () => namespace.namespace_name || namespace.namespace_id,
              ),
            ),
          )
        : h(
        "div",
        {
          style:
            "display: flex; flex-wrap: wrap; gap: 8px 16px; align-items: center;",
        },
        row.allowed_databases.map((name) =>
          h(
            "div",
            {
              style:
                "display: inline-flex; align-items: center; gap: 6px; white-space: nowrap;",
            },
            [
              h(
                NTag,
                { size: "small", bordered: false },
                { default: () => name },
              ),
              h(NSwitch, {
                size: "small",
                value: name === row.default_schema,
                disabled: savingId.value === row.id,
                "onUpdate:value": (on: boolean) => {
                  if (on) void setRowDefault(row, name);
                },
              }),
              h("span", "Default"),
            ],
          ),
        ),
      ),
  },
  {
    title: "Readonly",
    key: "readonly",
    width: 120,
    render: (row) =>
      h(
        NTag,
        { type: row.readonly ? "info" : "default", size: "small", bordered: false },
        { default: () => (row.readonly ? "readonly" : "read-write") },
      ),
  },
  {
    title: "Prod",
    key: "prod",
    width: 90,
    render: (row) =>
      h(
        NTag,
        { type: row.prod ? "warning" : "default", size: "small", bordered: false },
        { default: () => (row.prod ? "prod" : "dev") },
      ),
  },
  {
    title: "",
    key: "actions",
    width: 150,
    fixed: narrowTable.value ? undefined : "right",
    render: (row) =>
      h(NSpace, { size: "small", wrap: false }, () => [
        h(NButton, { size: "small", onClick: () => openEdit(row) }, () => "Edit"),
        h(
          NButton,
          {
            size: "small",
            onClick: () => handleTestForRow(row),
          },
          () => "Test",
        ),
      ]),
  },
]);

async function testNacosConnection(settings: Pick<NacosConnection, "endpoint" | "username" | "password_env">) {
  const { endpoint, username, password_env } = settings;
  try {
    const resp = await fetch("/api/connections/nacos/test", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ endpoint, username, password_env }),
    });
    if (resp.status === 401) {
      goToLogin();
      return;
    }
    const body = await resp.json();
    if (!resp.ok) {
      message.error(errorDetail(body, "Nacos connection failed"));
    } else if (body.publish_available) {
      message.success(body.message);
    } else {
      message.warning(body.message);
    }
  } catch {
    message.error("Test failed — is the server running?");
  }
}

async function handleTestForRow(conn: Connection) {
  if (conn.connection_type === "nacos") {
    await testNacosConnection(conn);
    return;
  }
  const payload: Record<string, unknown> = {
    name: conn.name,
    host: conn.host,
    username: conn.username,
    password_env: conn.password_env,
    allowed_databases: conn.allowed_databases,
    default_schema: conn.default_schema,
    readonly: conn.readonly,
    prod: conn.prod,
  };
  if (conn.port !== null) {
    payload.port = conn.port;
  }

  const resp = await fetch("/api/connections/test", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });

  if (resp.status === 401) {
    goToLogin();
    return;
  }
  const body = await resp.json();
  if (resp.ok) {
    message.success("Connection successful");
  } else {
    message.error(errorDetail(body, "Connection failed"));
  }
}
</script>

<template>
  <NLayout>
    <NLayoutContent class="connections-content">
      <NCard title="Connections">
        <template #header-extra>
          <NButton type="primary" @click="openCreate">New connection</NButton>
        </template>
        <NDataTable
          :columns="columns"
          :data="connections"
          :loading="loading"
          :row-key="(row: Connection) => row.id"
          :scroll-x="1690"
        />
      </NCard>

      <NModal
        v-model:show="showModal"
        preset="card"
        :title="editingId ? 'Edit connection' : 'New connection'"
        style="width: 720px"
        :mask-closable="!saving"
      >
        <NForm @submit.prevent="handleSave">
          <NFormItem label="Type">
            <NSelect
              v-model:value="form.connectionType"
              :options="connectionTypes"
              :disabled="editingId !== null || saving"
            />
          </NFormItem>
          <NFormItem label="Name">
            <NInput
              v-model:value="form.name"
              placeholder="Plain identifier, e.g. analytics_db"
              :disabled="saving"
            />
          </NFormItem>
          <NFormItem v-if="isNacos" label="Nacos Console endpoint">
            <NInput
              v-model:value="form.endpoint"
              placeholder="https://nacos.example.com"
              :disabled="saving"
            />
          </NFormItem>
          <NFormItem v-if="!isNacos" label="Host">
            <NInput
              v-model:value="form.host"
              placeholder="e.g. db.example.com"
              :disabled="saving"
            />
          </NFormItem>
          <NFormItem v-if="!isNacos" label="Port (optional)">
            <NInputNumber
              v-model:value="form.port"
              placeholder="Defaults to 3306"
              :min="1"
              :max="65535"
              :disabled="saving"
              style="width: 100%"
            />
          </NFormItem>
          <NFormItem label="Username">
            <NInput
              v-model:value="form.username"
              :placeholder="isNacos ? 'Nacos user' : 'Database user'"
              :disabled="saving"
            />
          </NFormItem>
          <NFormItem label="Password env var">
            <NInput
              v-model:value="form.passwordEnv"
              :placeholder="isNacos ? 'e.g. NACOS_PASSWORD' : 'e.g. ANALYTICS_DB_PASSWORD'"
              :disabled="saving"
            />
          </NFormItem>
          <NFormItem v-if="isNacos" label="Allowed namespaces">
            <div style="display: grid; gap: 8px; width: 100%">
              <div>
                <NButton
                  size="small"
                  attr-type="button"
                  :loading="loadingNamespaces"
                  :disabled="saving"
                  @click="loadNamespaceOptions"
                >
                  {{ availableNamespaces === null ? "Load namespaces" : "Refresh namespaces" }}
                </NButton>
              </div>
              <NDataTable
                v-if="namespaceRows.length || availableNamespaces !== null"
                size="small"
                :columns="namespaceColumns"
                :data="namespaceRows"
                :row-key="(row: NamespaceRow) => row.namespace_id"
                :checked-row-keys="selectedNamespaceIds"
                :loading="loadingNamespaces"
                :max-height="220"
                @update:checked-row-keys="(keys) => (selectedNamespaceIds = keys.map(String))"
              />
            </div>
          </NFormItem>
          <NFormItem v-else label="Allowed databases">
            <div style="display: flex; flex-direction: column; gap: 8px; width: 100%">
              <div
                v-for="(row, index) in databases"
                :key="index"
                style="display: flex; align-items: center; gap: 8px"
              >
                <div style="flex: 1; min-width: 0">
                  <NInput
                    :value="row.name"
                    placeholder="Plain identifier"
                    :disabled="saving"
                    @update:value="(value) => (row.name = value)"
                    @blur="onDatabaseBlur"
                  />
                </div>
                <span style="flex-shrink: 0; white-space: nowrap">Default</span>
                <NSwitch
                  :value="row.isDefault"
                  :disabled="saving"
                  style="flex-shrink: 0"
                  @update:value="(on) => onDefaultToggle(index, on)"
                />
                <NButton
                  size="small"
                  attr-type="button"
                  :disabled="saving"
                  style="flex-shrink: 0"
                  @click="removeDatabase(index)"
                >
                  Remove
                </NButton>
              </div>
              <div>
                <NButton
                  size="small"
                  attr-type="button"
                  :disabled="saving"
                  @click="addDatabase"
                >
                  Add
                </NButton>
              </div>
            </div>
          </NFormItem>
          <NFormItem label="Readonly">
            <NSwitch v-model:value="form.readonly" :disabled="saving" />
          </NFormItem>
          <NFormItem label="Prod">
            <NSwitch v-model:value="form.prod" :disabled="saving" />
          </NFormItem>
          <NSpace justify="end">
            <NButton attr-type="button" :disabled="saving" @click="showModal = false">
              Cancel
            </NButton>
            <NButton
              attr-type="button"
              :disabled="saving"
              :loading="testing"
              @click="handleTest"
            >
              Test
            </NButton>
            <NButton
              type="primary"
              attr-type="submit"
              :loading="saving"
              :disabled="isNacos && loadingNamespaces"
            >
              {{ editingId ? "Save changes" : "Create" }}
            </NButton>
          </NSpace>
        </NForm>
      </NModal>
    </NLayoutContent>
  </NLayout>
</template>

<style scoped>
.connections-content {
  padding: 16px clamp(12px, 3vw, 24px);
}

:deep(.connection-address) {
  overflow-wrap: anywhere;
}
</style>
