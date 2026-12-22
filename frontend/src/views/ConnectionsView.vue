<script setup lang="ts">
import { h, onMounted, ref } from "vue";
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

const router = useRouter();
const message = useMessage();

const connections = ref<Connection[]>([]);
const loading = ref(false);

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
  allowedDatabases: "",
  readonly: false,
  prod: false,
});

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
    allowedDatabases: "",
    readonly: false,
    prod: false,
  };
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
    allowedDatabases: conn.allowed_databases.join(", "),
    readonly: conn.readonly,
    prod: conn.prod,
  };
  showModal.value = true;
}

async function handleSave() {
  saving.value = true;
  try {
    const allowedDatabases = form.value.allowedDatabases
      .split(",")
      .map((db) => db.trim())
      .filter((db) => db.length > 0);

    const payload: Record<string, unknown> = {
      name: form.value.name,
      host: form.value.host,
      username: form.value.username,
      password_env: form.value.passwordEnv,
      allowed_databases: allowedDatabases,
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
        const body = await resp.json();
        if (typeof body?.detail === "string") detail = body.detail;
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
  testing.value = true;
  try {
    const allowedDatabases = form.value.allowedDatabases
      .split(",")
      .map((db) => db.trim())
      .filter((db) => db.length > 0);

    const payload: Record<string, unknown> = {
      name: form.value.name || "_test",
      host: form.value.host,
      username: form.value.username,
      password_env: form.value.passwordEnv,
      allowed_databases:
        allowedDatabases.length > 0 ? allowedDatabases : ["_test"],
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
      message.error(body?.detail || "Connection failed");
    }
  } catch {
    message.error("Test failed — is the server running?");
  } finally {
    testing.value = false;
  }
}

const columns: DataTableColumns<Connection> = [
  { title: "Name", key: "name" },
  { title: "Host", key: "host" },
  { title: "Port", key: "port" },
  { title: "Username", key: "username" },
  { title: "Password env", key: "password_env" },
  {
    title: "Allowed databases",
    key: "allowed_databases",
    render: (row) => row.allowed_databases.join(", "),
  },
  { title: "Default schema", key: "default_schema" },
  {
    title: "Readonly",
    key: "readonly",
    render: (row) =>
      h(
        NTag,
        { type: row.readonly ? "info" : "default", size: "small", bordered: false },
        { default: () => (row.readonly ? "readonly" : "read-write") }
      ),
  },
  {
    title: "Prod",
    key: "prod",
    render: (row) =>
      h(
        NTag,
        { type: row.prod ? "warning" : "default", size: "small", bordered: false },
        { default: () => (row.prod ? "prod" : "dev") }
      ),
  },
  {
    title: "",
    key: "actions",
    render: (row) =>
      h(NSpace, { size: "small" }, () => [
        h(NButton, { size: "small", onClick: () => openEdit(row) }, () => "Edit"),
        h(
          NButton,
          {
            size: "small",
            onClick: () => handleTestForRow(row),
          },
          () => "Test"
        ),
      ]),
  },
];

async function handleTestForRow(conn: Connection) {
  const payload: Record<string, unknown> = {
    name: conn.name,
    host: conn.host,
    username: conn.username,
    password_env: conn.password_env,
    allowed_databases: conn.allowed_databases,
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
    message.error(body?.detail || "Connection failed");
  }
}
</script>

<template>
  <NLayout>
    <NLayoutHeader bordered style="padding: 16px 24px">
      <span style="font-size: 18px; font-weight: 600">DuckDB MCP — Connections</span>
    </NLayoutHeader>
    <NLayoutContent style="padding: 24px; max-width: 1200px; margin: 0 auto">
      <NCard title="Connections">
        <template #header-extra>
          <NButton type="primary" @click="openCreate">New connection</NButton>
        </template>
        <NDataTable
          :columns="columns"
          :data="connections"
          :loading="loading"
          :row-key="(row: Connection) => row.id"
          :scroll-x="1100"
        />
      </NCard>

      <NModal
        v-model:show="showModal"
        preset="card"
        :title="editingId ? 'Edit connection' : 'New connection'"
        style="width: 520px"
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
            <NInput
              v-model:value="form.allowedDatabases"
              placeholder="Comma-separated, e.g. analytics, reporting"
              :disabled="saving"
            />
          </NFormItem>
          <NFormItem label="Readonly">
            <NSwitch v-model:value="form.readonly" :disabled="saving" />
          </NFormItem>
          <NFormItem label="Prod">
            <NSwitch v-model:value="form.prod" :disabled="saving" />
          </NFormItem>
          <NSpace justify="end">
            <NButton :disabled="saving" @click="showModal = false">Cancel</NButton>
            <NButton :disabled="saving" :loading="testing" @click="handleTest">Test</NButton>
            <NButton type="primary" attr-type="submit" :loading="saving">
              {{ editingId ? "Save changes" : "Create" }}
            </NButton>
          </NSpace>
        </NForm>
      </NModal>
    </NLayoutContent>
  </NLayout>
</template>