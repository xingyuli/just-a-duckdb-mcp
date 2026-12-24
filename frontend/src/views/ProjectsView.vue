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
  NLayout,
  NLayoutContent,
  NLayoutHeader,
  NModal,
  NPopconfirm,
  NSpace,
  NTooltip,
  useMessage,
  type DataTableColumns,
} from "naive-ui";

interface Project {
  id: string;
  path: string;
  token_count: number;
  created_at: string;
}

const router = useRouter();
const message = useMessage();

const projects = ref<Project[]>([]);
const loading = ref(false);
const showModal = ref(false);
const saving = ref(false);
const editingId = ref<string | null>(null);
const pathValue = ref("");

function goToLogin() {
  router.push("/login");
}

async function errorDetail(resp: Response, fallback: string) {
  try {
    const body = await resp.json();
    if (typeof body?.detail === "string") return body.detail;
  } catch {
    // keep the fallback
  }
  return fallback;
}

async function loadProjects() {
  loading.value = true;
  try {
    const resp = await fetch("/api/projects");
    if (resp.status === 401) {
      goToLogin();
      return;
    }
    if (!resp.ok) {
      message.error("Failed to load projects");
      return;
    }
    projects.value = await resp.json();
  } catch {
    message.error("Failed to load projects — is the server running?");
  } finally {
    loading.value = false;
  }
}

onMounted(loadProjects);

function openCreate() {
  editingId.value = null;
  pathValue.value = "";
  showModal.value = true;
}

function openEdit(project: Project) {
  editingId.value = project.id;
  pathValue.value = project.path;
  showModal.value = true;
}

async function handleSave() {
  const path = pathValue.value.trim();
  if (!path.startsWith("/")) return;
  saving.value = true;
  try {
    const editing = editingId.value;
    const resp = await fetch(editing ? `/api/projects/${editing}` : "/api/projects", {
      method: editing ? "PATCH" : "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    });
    if (resp.status === 401) {
      goToLogin();
      return;
    }
    if (!resp.ok) {
      message.error(await errorDetail(resp, "Save failed"));
      return;
    }
    message.success(editing ? "Path updated" : "Project added");
    showModal.value = false;
    await loadProjects();
  } catch {
    message.error("Save failed — is the server running?");
  } finally {
    saving.value = false;
  }
}

async function handleDelete(id: string) {
  try {
    const resp = await fetch(`/api/projects/${id}`, { method: "DELETE" });
    if (resp.status === 401) {
      goToLogin();
      return false;
    }
    if (!resp.ok) {
      message.error(await errorDetail(resp, "Could not delete the project."));
      return false;
    }
    message.success("Project deleted");
    await loadProjects();
    return true;
  } catch {
    message.error("Could not delete the project. Try again.");
    return false;
  }
}

const columns: DataTableColumns<Project> = [
  { title: "ID", key: "id", width: 110 },
  {
    title: "Path",
    key: "path",
    render: (row) =>
      h("span", { style: "white-space: normal; word-break: break-all" }, row.path),
  },
  { title: "Tokens", key: "token_count", width: 100 },
  {
    title: "",
    key: "actions",
    width: 180,
    render: (row) => {
      const edit = h(
        NButton,
        { size: "small", onClick: () => openEdit(row) },
        { default: () => "Edit path" },
      );
      if (row.token_count > 0) {
        return h(NSpace, { size: "small", wrap: false }, () => [
          edit,
          h(NTooltip, null, {
            trigger: () =>
              h("span", [
                h(
                  NButton,
                  { size: "small", type: "error", disabled: true },
                  { default: () => "Delete" },
                ),
              ]),
            default: () => "Delete the tokens for this project first.",
          }),
        ]);
      }
      return h(NSpace, { size: "small", wrap: false }, () => [
        edit,
        h(
          NPopconfirm,
          {
            negativeText: "Cancel",
            positiveText: "Delete",
            positiveButtonProps: { type: "error" },
            onPositiveClick: () => handleDelete(row.id),
          },
          {
            trigger: () =>
              h(NButton, { size: "small", type: "error" }, { default: () => "Delete" }),
            default: () => "Delete this project?",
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
      <span style="font-size: 18px; font-weight: 600">DuckDB MCP — Projects</span>
    </NLayoutHeader>
    <NLayoutContent style="padding: 24px; max-width: 1200px; margin: 0 auto">
      <NCard title="Projects">
        <template #header-extra>
          <NButton type="primary" @click="openCreate">New project</NButton>
        </template>
        <NDataTable
          :columns="columns"
          :data="projects"
          :loading="loading"
          :row-key="(row: Project) => row.id"
        />
      </NCard>

      <NModal
        v-model:show="showModal"
        preset="card"
        :title="editingId ? 'Edit path' : 'New project'"
        style="width: 520px"
        :mask-closable="!saving"
      >
        <NForm @submit.prevent="handleSave">
          <NFormItem label="Path">
            <NInput
              v-model:value="pathValue"
              placeholder="/absolute/path"
              :disabled="saving"
            />
          </NFormItem>
          <p v-if="pathValue.trim() && !pathValue.trim().startsWith('/')" style="color: #c24a3a">
            Path must start with /.
          </p>
          <NSpace justify="end">
            <NButton :disabled="saving" @click="showModal = false">Cancel</NButton>
            <NButton
              type="primary"
              attr-type="submit"
              :loading="saving"
              :disabled="!pathValue.trim().startsWith('/')"
            >
              Save
            </NButton>
          </NSpace>
        </NForm>
      </NModal>
    </NLayoutContent>
  </NLayout>
</template>
