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
  NSpace,
  NTag,
  useMessage,
  type DataTableColumns,
} from "naive-ui";

interface Script {
  id: string;
  connection_ids: string[];
  sql: string;
  state: string;
  reason: string | null;
  executed_sql: string | null;
  prod_involved: boolean;
  created_at: string;
}

const router = useRouter();
const message = useMessage();

const scripts = ref<Script[]>([]);
const loading = ref(false);

const rejectModal = ref(false);
const rejecting = ref(false);
const rejectScriptId = ref<string | null>(null);
const rejectReason = ref("");

function goToLogin() {
  router.push("/login");
}

async function loadScripts() {
  loading.value = true;
  try {
    const resp = await fetch("/api/scripts");
    if (resp.status === 401) {
      goToLogin();
      return;
    }
    if (!resp.ok) {
      message.error("Failed to load scripts");
      return;
    }
    scripts.value = await resp.json();
  } catch {
    message.error("Failed to load scripts — is the server running?");
  } finally {
    loading.value = false;
  }
}

onMounted(loadScripts);

async function handleApprove(id: string) {
  try {
    const resp = await fetch(`/api/scripts/${id}/approve`, { method: "POST" });
    if (resp.status === 401) {
      goToLogin();
      return;
    }
    if (!resp.ok) {
      let detail = "Approve failed";
      try {
        const body = await resp.json();
        if (typeof body?.detail === "string") detail = body.detail;
      } catch {
        // keep the fallback message
      }
      message.error(detail);
      await loadScripts();
      return;
    }
    const data = await resp.json();
    if (data.rows !== undefined) {
      message.success(`Script approved — ${data.rows.length} row(s) returned`);
    } else {
      message.success("Script approved");
    }
    await loadScripts();
  } catch {
    message.error("Approve failed — is the server running?");
  }
}

function openReject(id: string) {
  rejectScriptId.value = id;
  rejectReason.value = "";
  rejectModal.value = true;
}

async function handleReject() {
  if (!rejectScriptId.value || !rejectReason.value.trim()) return;
  rejecting.value = true;
  try {
    const resp = await fetch(`/api/scripts/${rejectScriptId.value}/reject`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ reason: rejectReason.value.trim() }),
    });
    if (resp.status === 401) {
      goToLogin();
      return;
    }
    if (!resp.ok) {
      let detail = "Reject failed";
      try {
        const body = await resp.json();
        if (typeof body?.detail === "string") detail = body.detail;
      } catch {
        // keep the fallback message
      }
      message.error(detail);
      rejectModal.value = false;
      await loadScripts();
      return;
    }
    message.success("Script rejected");
    rejectModal.value = false;
    await loadScripts();
  } catch {
    message.error("Reject failed — is the server running?");
  } finally {
    rejecting.value = false;
  }
}

async function handleIgnore(id: string) {
  try {
    const resp = await fetch(`/api/scripts/${id}/ignore`, { method: "POST" });
    if (resp.status === 401) {
      goToLogin();
      return;
    }
    if (!resp.ok) {
      let detail = "Ignore failed";
      try {
        const body = await resp.json();
        if (typeof body?.detail === "string") detail = body.detail;
      } catch {
        // keep the fallback message
      }
      message.error(detail);
      await loadScripts();
      return;
    }
    message.success("Script ignored");
    await loadScripts();
  } catch {
    message.error("Ignore failed — is the server running?");
  }
}

function stateTagType(state: string): "warning" | "success" | "error" | "default" {
  switch (state) {
    case "WAIT_FOR_APPROVAL":
      return "warning";
    case "APPROVED":
      return "success";
    case "REJECTED":
    case "FAILED":
      return "error";
    default:
      return "default";
  }
}

const columns: DataTableColumns<Script> = [
  {
    title: "SQL",
    key: "sql",
    ellipsis: { tooltip: true },
    width: 300,
  },
  {
    title: "State",
    key: "state",
    width: 170,
    render: (row) =>
      h(
        NTag,
        { type: stateTagType(row.state), size: "small", bordered: false },
        { default: () => row.state }
      ),
  },
  {
    title: "Prod",
    key: "prod_involved",
    width: 80,
    render: (row) =>
      row.prod_involved
        ? h(
            NTag,
            { type: "warning", size: "small", bordered: false },
            { default: () => "PROD" }
          )
        : null,
  },
  {
    title: "Reason",
    key: "reason",
    width: 180,
    ellipsis: { tooltip: true },
    render: (row) => row.reason ?? null,
  },
  {
    title: "Executed SQL",
    key: "executed_sql",
    width: 250,
    ellipsis: { tooltip: true },
    render: (row) => row.executed_sql ?? null,
  },
  {
    title: "Created",
    key: "created_at",
    width: 180,
  },
  {
    title: "",
    key: "actions",
    width: 260,
    render: (row) =>
      row.state === "WAIT_FOR_APPROVAL"
        ? h(
            NSpace,
            {},
            {
              default: () => [
                h(
                  NButton,
                  {
                    size: "small",
                    type: "primary",
                    onClick: () => handleApprove(row.id),
                  },
                  { default: () => "Approve" }
                ),
                h(
                  NButton,
                  {
                    size: "small",
                    type: "warning",
                    onClick: () => openReject(row.id),
                  },
                  { default: () => "Reject" }
                ),
                h(
                  NButton,
                  {
                    size: "small",
                    onClick: () => handleIgnore(row.id),
                  },
                  { default: () => "Ignore" }
                ),
              ],
            }
          )
        : null,
  },
];
</script>

<template>
  <NLayout>
    <NLayoutHeader bordered style="padding: 16px 24px">
      <span style="font-size: 18px; font-weight: 600">DuckDB MCP — Scripts</span>
    </NLayoutHeader>
    <NLayoutContent style="padding: 24px; max-width: 1400px; margin: 0 auto">
      <NCard title="Scripts">
        <NDataTable
          :columns="columns"
          :data="scripts"
          :loading="loading"
          :row-key="(row: Script) => row.id"
          :scroll-x="1300"
        />
      </NCard>

      <NModal
        v-model:show="rejectModal"
        preset="card"
        title="Reject script"
        style="width: 520px"
        :mask-closable="!rejecting"
      >
        <NForm @submit.prevent="handleReject">
          <NFormItem label="Reason">
            <NInput
              v-model:value="rejectReason"
              placeholder="Why is this script being rejected?"
              :disabled="rejecting"
            />
          </NFormItem>
          <NSpace justify="end">
            <NButton :disabled="rejecting" @click="rejectModal = false">
              Cancel
            </NButton>
            <NButton
              type="error"
              attr-type="submit"
              :loading="rejecting"
              :disabled="!rejectReason.trim()"
            >
              Reject
            </NButton>
          </NSpace>
        </NForm>
      </NModal>
    </NLayoutContent>
  </NLayout>
</template>