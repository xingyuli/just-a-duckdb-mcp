<script setup lang="ts">
import { h, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import {
  NButton,
  NCard,
  NDataTable,
  NForm,
  NFormItem,
  NIcon,
  NInput,
  NInputGroup,
  NLayout,
  NLayoutContent,
  NLayoutHeader,
  NModal,
  NPopconfirm,
  NPopover,
  NSelect,
  NSpace,
  NSwitch,
  NTag,
  NTooltip,
  useMessage,
  type DataTableColumns,
} from "naive-ui";

interface Token {
  id: string;
  name: string;
  project_id: string | null;
  project_path: string | null;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
}

interface ProjectOption {
  label: string;
  value: string;
  path: string;
}

const TOKEN_NAME = /^[a-z][a-z0-9-]{0,30}$/;

function tokenStem(raw: string): string | null {
  const name = raw.trim().toLowerCase();
  if (!TOKEN_NAME.test(name) || name.endsWith("-g") || name.endsWith("-p")) return null;
  return name;
}

function publicTokenId(name: string, projectId: string | null): string {
  return projectId ? `${name}-p-${projectId}` : `${name}-g`;
}

function tokenIdAsEnv(id: string): string {
  return id.toUpperCase().replace(/-/g, "_");
}

const CopyGlyph = () =>
  h("svg", {
    viewBox: "0 0 24 24",
    width: "14",
    height: "14",
    fill: "none",
    stroke: "currentColor",
    "stroke-width": "2",
    "stroke-linecap": "round",
    "stroke-linejoin": "round",
  }, [
    h("rect", { x: "9", y: "9", width: "13", height: "13", rx: "2" }),
    h("path", { d: "M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" }),
  ]);

const router = useRouter();
const message = useMessage();

const tokens = ref<Token[]>([]);
const loading = ref(false);
const deleting = ref(new Set<string>());

const showModal = ref(false);
const saving = ref(false);
const newTokenName = ref("");
const createdSecret = ref("");
const projectKind = ref(false);
const newProjectId = ref<string | null>(null);
const projects = ref<ProjectOption[]>([]);

const showRenameModal = ref(false);
const renaming = ref(false);
const renameTokenId = ref("");
const renameTokenName = ref("");
const renameProjectId = ref<string | null>(null);

function goToLogin() {
  router.push("/login");
}

async function loadTokens() {
  loading.value = true;
  try {
    const resp = await fetch("/api/tokens");
    if (resp.status === 401) {
      goToLogin();
      return;
    }
    if (!resp.ok) {
      message.error("Failed to load tokens");
      return;
    }
    tokens.value = await resp.json();
  } catch {
    message.error("Failed to load tokens — is the server running?");
  } finally {
    loading.value = false;
  }
}

onMounted(loadTokens);

async function loadProjects() {
  const resp = await fetch("/api/projects");
  if (resp.status === 401) {
    goToLogin();
    return;
  }
  if (!resp.ok) return;
  const rows: { id: string; path: string }[] = await resp.json();
  projects.value = rows.map((row) => ({ label: row.id, value: row.id, path: row.path }));
}

function openCreate() {
  newTokenName.value = "";
  createdSecret.value = "";
  projectKind.value = false;
  newProjectId.value = null;
  showModal.value = true;
  loadProjects().catch(() => {
    message.error("Failed to load projects — is the server running?");
  });
}

function renderProjectLabel(option: ProjectOption) {
  return h("div", { style: "padding: 4px 0; white-space: normal" }, [
    h("div", option.value),
    h("div", { style: "color: #5c6b7a; font-size: 12px; word-break: break-all" }, option.path),
  ]);
}

async function handleCreate() {
  const stem = tokenStem(newTokenName.value);
  if (!stem || (projectKind.value && !newProjectId.value)) return;
  saving.value = true;
  try {
    const resp = await fetch("/api/tokens", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        name: stem,
        project_id: projectKind.value ? newProjectId.value : null,
      }),
    });
    if (resp.status === 401) {
      goToLogin();
      return;
    }
    if (!resp.ok) {
      let detail = "Create failed";
      try {
        const body = await resp.json();
        if (typeof body?.detail === "string") detail = body.detail;
      } catch {
        // keep the fallback message
      }
      message.error(detail);
      return;
    }
    const data = await resp.json();
    createdSecret.value = data.secret;
    message.success("Token created");
    await loadTokens();
  } catch {
    message.error("Create failed — is the server running?");
  } finally {
    saving.value = false;
  }
}

async function copyCreatedSecret() {
  try {
    await navigator.clipboard.writeText(createdSecret.value);
    message.success("Token copied");
  } catch {
    message.error("Could not copy the token. Select the secret and copy it manually.");
  }
}

async function copyTokenIdAsEnv(id: string) {
  const text = tokenIdAsEnv(id);
  try {
    await navigator.clipboard.writeText(text);
    message.success(`Copied ${text}`);
  } catch {
    message.error("Could not copy the token id. Select the id and copy it manually.");
  }
}

function openRename(token: Token) {
  renameTokenId.value = token.id;
  renameTokenName.value = token.name;
  renameProjectId.value = token.project_id;
  showRenameModal.value = true;
}

async function handleRename() {
  const stem = tokenStem(renameTokenName.value);
  if (!stem || !renameTokenId.value) return;
  renaming.value = true;
  try {
    const resp = await fetch(`/api/tokens/${renameTokenId.value}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: stem }),
    });
    if (resp.status === 401) {
      goToLogin();
      return;
    }
    if (!resp.ok) {
      let detail = "Rename failed";
      try {
        const body = await resp.json();
        if (typeof body?.detail === "string") detail = body.detail;
      } catch {
        // keep the fallback message
      }
      message.error(detail);
      return;
    }
    message.success("Token renamed");
    showRenameModal.value = false;
    await loadTokens();
  } catch {
    message.error("Rename failed — is the server running?");
  } finally {
    renaming.value = false;
  }
}

async function handleRevoke(id: string) {
  try {
    const resp = await fetch(`/api/tokens/${id}/revoke`, {
      method: "POST",
    });
    if (resp.status === 401) {
      goToLogin();
      return;
    }
    if (!resp.ok) {
      message.error("Revoke failed");
      return;
    }
    message.success("Token revoked");
    await loadTokens();
  } catch {
    message.error("Revoke failed — is the server running?");
  }
}

async function handleDelete(id: string) {
  if (deleting.value.has(id)) return false;
  deleting.value.add(id);
  try {
    const resp = await fetch(`/api/tokens/${id}`, { method: "DELETE" });
    if (resp.status === 401) {
      goToLogin();
      return false;
    }
    if (!resp.ok) {
      const body = await resp.json().catch(() => null);
      message.error(typeof body?.detail === "string" ? body.detail : "Could not delete the token.");
      return false;
    }
    tokens.value = tokens.value.filter((token) => token.id !== id);
    message.success("Token deleted");
    return true;
  } catch {
    message.error("Could not delete the token. Try again.");
    return false;
  } finally {
    deleting.value.delete(id);
  }
}

function closeModal() {
  showModal.value = false;
  createdSecret.value = "";
  newTokenName.value = "";
  projectKind.value = false;
  newProjectId.value = null;
}

const createStem = () => tokenStem(newTokenName.value);
const createId = () => {
  const stem = createStem();
  if (!stem) return null;
  if (projectKind.value) {
    if (!newProjectId.value) return null;
    return publicTokenId(stem, newProjectId.value);
  }
  return publicTokenId(stem, null);
};
const createIdTaken = () => {
  const id = createId();
  return id != null && tokens.value.some((token) => token.id === id);
};
const renameStem = () => tokenStem(renameTokenName.value);
const renameNextId = () => {
  const stem = renameStem();
  if (!stem) return null;
  return publicTokenId(stem, renameProjectId.value);
};
const renameIdTaken = () => {
  const id = renameNextId();
  return (
    id != null &&
    tokens.value.some((token) => token.id === id && token.id !== renameTokenId.value)
  );
};

const columns: DataTableColumns<Token> = [
  {
    title: "ID",
    key: "id",
    render: (row) =>
      h("span", { style: "display: inline-flex; align-items: center; gap: 6px; white-space: nowrap" }, [
        row.id,
        h(NTooltip, { placement: "top" }, {
          trigger: () =>
            h(NButton, {
              text: true,
              size: "tiny",
              "aria-label": "Copy as env",
              style: "width: 22px; height: 22px; padding: 0",
              onClick: () => copyTokenIdAsEnv(row.id),
            }, {
              icon: () => h(NIcon, { size: 14 }, { default: CopyGlyph }),
            }),
          default: () => "Copy as env",
        }),
      ]),
  },
  { title: "Name", key: "name" },
  {
    title: "Project",
    key: "project_id",
    render: (row) => {
      if (!row.project_id) return "—";
      return h(
        NPopover,
        { trigger: "click" },
        {
          trigger: () =>
            h(
              NButton,
              { text: true, type: "primary" },
              { default: () => row.project_id },
            ),
          default: () =>
            h(
              "span",
              { style: "font-family: monospace; white-space: pre-wrap; word-break: break-all" },
              row.project_path ?? "",
            ),
        },
      );
    },
  },
  { title: "Created", key: "created_at" },
  {
    title: "Last used",
    key: "last_used_at",
    render: (row) => row.last_used_at ?? "—",
  },
  {
    title: "Revoked",
    key: "revoked_at",
    render: (row) =>
      row.revoked_at
        ? row.revoked_at
        : h(
            NTag,
            { type: "success", size: "small", bordered: false },
            { default: () => "active" }
          ),
  },
  {
    title: "",
    key: "actions",
    render: (row) => {
      const renameButton = h(
        NButton,
        { size: "small", onClick: () => openRename(row) },
        { default: () => "Rename" },
      );
      if (!row.revoked_at) {
        return h(NSpace, { size: "small", wrap: false }, () => [
          renameButton,
          h(
            NButton,
            { size: "small", type: "error", onClick: () => handleRevoke(row.id) },
            { default: () => "Revoke" },
          ),
        ]);
      }
      const pending = deleting.value.has(row.id);
      return h(NSpace, { size: "small", wrap: false }, () => [
        renameButton,
        h(
          NPopconfirm,
          {
            negativeText: "Cancel",
            positiveText: "Delete",
            positiveButtonProps: { type: "error", loading: pending },
            onPositiveClick: () => handleDelete(row.id),
          },
          {
            trigger: () => h(
              NButton, { size: "small", type: "error", loading: pending },
              { default: () => "Delete" },
            ),
            default: () => `Permanently delete “${row.name}”?`,
          },
        ),
      ]);
    },
  },
];
</script>

<template>
  <NLayout>
    <NLayoutHeader bordered style="padding: 16px 24px">
      <span style="font-size: 18px; font-weight: 600">DuckDB MCP — Tokens</span>
    </NLayoutHeader>
    <NLayoutContent style="padding: 24px; max-width: 1200px; margin: 0 auto">
      <NCard title="MCP Tokens">
        <template #header-extra>
          <NButton type="primary" @click="openCreate">New token</NButton>
        </template>
        <NDataTable
          :columns="columns"
          :data="tokens"
          :loading="loading"
          :row-key="(row: Token) => row.id"
          :scroll-x="1040"
        />
      </NCard>

      <NModal
        v-model:show="showModal"
        preset="card"
        title="New token"
        style="width: 520px"
        :mask-closable="!saving"
        @close="closeModal"
      >
        <!-- Form phase: no secret yet -->
        <NForm
          v-if="!createdSecret"
          @submit.prevent="handleCreate"
        >
          <NFormItem label="Kind">
            <NSpace align="center">
              <span>General</span>
              <NSwitch v-model:value="projectKind" :disabled="saving" />
              <span>Project token</span>
            </NSpace>
          </NFormItem>
          <NFormItem v-if="projectKind" label="Project">
            <NSelect
              v-model:value="newProjectId"
              :options="projects"
              :render-label="renderProjectLabel"
              placeholder="Select a project"
              :disabled="saving"
            />
          </NFormItem>
          <p v-if="projectKind && projects.length === 0" style="margin-top: 0">
            Add a project on the Projects page first.
          </p>
          <NFormItem label="Token name">
            <NInput
              v-model:value="newTokenName"
              placeholder="e.g. codex"
              :disabled="saving"
            />
          </NFormItem>
          <p v-if="createId()" style="margin-top: 0">Id: {{ createId() }}</p>
          <p v-else-if="newTokenName.trim()" style="margin-top: 0; color: #c24a3a">
            Name must be a lowercase slug of at most 31 characters, starting with a letter, and must not end in -g or -p.
          </p>
          <p v-if="createIdTaken()" style="color: #c24a3a">A token with this id already exists.</p>
          <NSpace justify="end">
            <NButton :disabled="saving" @click="showModal = false">Cancel</NButton>
            <NButton
              type="primary"
              attr-type="submit"
              :loading="saving"
              :disabled="!createId() || (projectKind && !newProjectId) || createIdTaken()"
            >
              Create
            </NButton>
          </NSpace>
        </NForm>

        <!-- Secret display phase -->
        <div v-else>
          <p style="margin-bottom: 12px; font-weight: 500">
            Token created. Copy this secret now — <strong>it will not be shown again.</strong>
          </p>
          <NInputGroup>
            <NInput
              :value="createdSecret"
              readonly
              style="font-family: monospace; font-size: 14px"
            />
            <NButton @click="copyCreatedSecret">Copy</NButton>
          </NInputGroup>
          <NSpace justify="end" style="margin-top: 16px">
            <NButton type="primary" @click="closeModal">Done</NButton>
          </NSpace>
        </div>
      </NModal>

      <NModal
        v-model:show="showRenameModal"
        preset="card"
        title="Rename token"
        style="width: 520px"
        :mask-closable="!renaming"
      >
        <NForm @submit.prevent="handleRename">
          <p style="margin-top: 0">Current id: {{ renameTokenId }}</p>
          <NFormItem label="Token name">
            <NInput
              v-model:value="renameTokenName"
              placeholder="e.g. codex"
              :disabled="renaming"
            />
          </NFormItem>
          <p v-if="renameNextId()" style="margin-top: 0">New id: {{ renameNextId() }}</p>
          <p v-else-if="renameTokenName.trim()" style="margin-top: 0; color: #c24a3a">
            Name must be a lowercase slug of at most 31 characters, starting with a letter, and must not end in -g or -p.
          </p>
          <p v-if="renameIdTaken()" style="color: #c24a3a">A token with this id already exists.</p>
          <NSpace justify="end">
            <NButton :disabled="renaming" @click="showRenameModal = false">Cancel</NButton>
            <NButton
              type="primary"
              attr-type="submit"
              :loading="renaming"
              :disabled="!renameNextId() || renameIdTaken()"
            >
              Rename
            </NButton>
          </NSpace>
        </NForm>
      </NModal>
    </NLayoutContent>
  </NLayout>
</template>
