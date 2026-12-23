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
  NInputGroup,
  NLayout,
  NLayoutContent,
  NLayoutHeader,
  NModal,
  NPopconfirm,
  NSpace,
  NTag,
  useMessage,
  type DataTableColumns,
} from "naive-ui";

interface Token {
  id: string;
  name: string;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
}

const router = useRouter();
const message = useMessage();

const tokens = ref<Token[]>([]);
const loading = ref(false);
const deleting = ref(new Set<string>());

const showModal = ref(false);
const saving = ref(false);
const newTokenName = ref("");
const createdSecret = ref("");

const showRenameModal = ref(false);
const renaming = ref(false);
const renameTokenId = ref("");
const renameTokenName = ref("");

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

function openCreate() {
  newTokenName.value = "";
  createdSecret.value = "";
  showModal.value = true;
}

async function handleCreate() {
  if (!newTokenName.value.trim()) return;
  saving.value = true;
  try {
    const resp = await fetch("/api/tokens", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: newTokenName.value.trim() }),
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

function openRename(token: Token) {
  renameTokenId.value = token.id;
  renameTokenName.value = token.name;
  showRenameModal.value = true;
}

async function handleRename() {
  const name = renameTokenName.value.trim();
  if (!name || !renameTokenId.value) return;
  renaming.value = true;
  try {
    const resp = await fetch(`/api/tokens/${renameTokenId.value}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name }),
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
}

const columns: DataTableColumns<Token> = [
  { title: "ID", key: "id" },
  { title: "Name", key: "name" },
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
          <NFormItem label="Token name">
            <NInput
              v-model:value="newTokenName"
              placeholder="e.g. my-cli-token"
              :disabled="saving"
            />
          </NFormItem>
          <NSpace justify="end">
            <NButton :disabled="saving" @click="showModal = false">Cancel</NButton>
            <NButton
              type="primary"
              attr-type="submit"
              :loading="saving"
              :disabled="!newTokenName.trim()"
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
          <NFormItem label="Token name">
            <NInput
              v-model:value="renameTokenName"
              placeholder="e.g. my-cli-token"
              :disabled="renaming"
            />
          </NFormItem>
          <NSpace justify="end">
            <NButton :disabled="renaming" @click="showRenameModal = false">Cancel</NButton>
            <NButton
              type="primary"
              attr-type="submit"
              :loading="renaming"
              :disabled="!renameTokenName.trim()"
            >
              Rename
            </NButton>
          </NSpace>
        </NForm>
      </NModal>
    </NLayoutContent>
  </NLayout>
</template>
