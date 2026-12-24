<script setup lang="ts">
import { computed, h, onMounted, ref } from "vue";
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
  NLayoutHeader,
  NModal,
  NSpace,
  NSwitch,
  NTag,
  useMessage,
  type DataTableColumns,
} from "naive-ui";

interface Connection {
  id: string;
  name: string;
  username: string;
  host: string;
  port: number | null;
  password_env: string;
  allowed_databases: string[];
  default_schema: string;
  readonly: boolean;
  prod: boolean;
  connection_type: string;
  created_at: string;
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

const showModal = ref(false);
const saving = ref(false);
const testing = ref(false);
const editingId = ref<string | null>(null);

const form = ref({
  name: "",
  host: "",
  port: null as number | null,
  username: "",
  passwordEnv: "",
  readonly: false,
  prod: false,
});
const databases = ref<DatabaseDraft[]>([{ name: "", isDefault: true }]);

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

onMounted(loadConnections);

function openCreate() {
  editingId.value = null;
  form.value = {
    name: "",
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
  editingId.value = conn.id;
  form.value = {
    name: conn.name,
    host: conn.host,
    port: conn.port,
    username: conn.username,
    passwordEnv: conn.password_env,
    readonly: conn.readonly,
    prod: conn.prod,
  };
  databases.value = conn.allowed_databases.map((name) => ({
    name,
    isDefault: name === conn.default_schema,
  }));
  if (databases.value.length === 0) {
    databases.value = [{ name: "", isDefault: true }];
  }
  showModal.value = true;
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
  const prepared = preparedDatabases();
  if ("error" in prepared) {
    message.error(prepared.error);
    return;
  }

  saving.value = true;
  try {
    const payload: Record<string, unknown> = {
      name: form.value.name,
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

async function handleTest() {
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

async function setRowDefault(conn: Connection, name: string) {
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

const columns = computed<DataTableColumns<Connection>>(() => [
  { title: "Name", key: "name", width: 180, ellipsis: { tooltip: true } },
  { title: "Host", key: "host", width: 260, ellipsis: { tooltip: true } },
  { title: "Port", key: "port", width: 80 },
  { title: "Username", key: "username", width: 150, ellipsis: { tooltip: true } },
  {
    title: "Password env",
    key: "password_env",
    width: 280,
    ellipsis: { tooltip: true },
  },
  {
    title: "Allowed databases",
    key: "allowed_databases",
    minWidth: 480,
    render: (row) =>
      h(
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
    fixed: "right",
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

async function handleTestForRow(conn: Connection) {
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
    <NLayoutHeader bordered style="padding: 16px 24px">
      <span style="font-size: 18px; font-weight: 600">DuckDB MCP — Connections</span>
    </NLayoutHeader>
    <NLayoutContent style="padding: 16px 24px">
      <NCard title="Connections">
        <template #header-extra>
          <NButton type="primary" @click="openCreate">New connection</NButton>
        </template>
        <NDataTable
          :columns="columns"
          :data="connections"
          :loading="loading"
          :row-key="(row: Connection) => row.id"
          :scroll-x="1600"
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
          <NFormItem label="Name">
            <NInput
              v-model:value="form.name"
              placeholder="Plain identifier, e.g. analytics_db"
              :disabled="saving"
            />
          </NFormItem>
          <NFormItem label="Host">
            <NInput
              v-model:value="form.host"
              placeholder="e.g. db.example.com"
              :disabled="saving"
            />
          </NFormItem>
          <NFormItem label="Port (optional)">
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
              placeholder="Database user"
              :disabled="saving"
            />
          </NFormItem>
          <NFormItem label="Password env var">
            <NInput
              v-model:value="form.passwordEnv"
              placeholder="Env var holding the password, e.g. ANALYTICS_DB_PASSWORD"
              :disabled="saving"
            />
          </NFormItem>
          <NFormItem label="Allowed databases">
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
            <NButton type="primary" attr-type="submit" :loading="saving">
              {{ editingId ? "Save changes" : "Create" }}
            </NButton>
          </NSpace>
        </NForm>
      </NModal>
    </NLayoutContent>
  </NLayout>
</template>
