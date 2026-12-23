<script setup lang="ts">
import { computed, h, nextTick, onMounted, ref } from "vue";
import { useRouter } from "vue-router";
import {
  NAlert,
  NButton,
  NCard,
  NDataTable,
  NLayout,
  NLayoutContent,
  NLayoutHeader,
  NModal,
  NTag,
  useMessage,
  type DataTableColumns,
} from "naive-ui";

interface Script {
  id: string;
  sql: string;
  state: string;
  reason: string | null;
  executed_sql: string | null;
  prod_involved: boolean;
  created_at: string;
}

type ScriptAction = "approve" | "reject" | "ignore";

interface ActionResult {
  state: string;
  reason?: string;
  error?: string;
  rows?: unknown[];
}

const router = useRouter();
const message = useMessage();

const scripts = ref<Script[]>([]);
const loading = ref(false);
const reviewOpen = ref(false);
const selectedScriptId = ref<string | null>(null);
const selectedScript = computed(() => scripts.value.find((script) => script.id === selectedScriptId.value));
const waitingForApproval = computed(() => selectedScript.value?.state === "WAIT_FOR_APPROVAL");
const pendingAction = ref<ScriptAction | null>(null);
const actionError = ref("");
const showRejectForm = ref(false);
const rejectReason = ref("");
const rejectInput = ref<HTMLTextAreaElement | null>(null);
const closeButton = ref<HTMLButtonElement | null>(null);

async function loadScripts() {
  loading.value = true;
  try {
    const resp = await fetch("/api/scripts");
    if (resp.status === 401) {
      router.push("/login");
      return;
    }
    if (!resp.ok) {
      message.error("Failed to load scripts");
      return;
    }
    scripts.value = await resp.json();
  } catch {
    message.error("Couldn't load scripts. Check the server connection and try again.");
  } finally {
    loading.value = false;
  }
}

onMounted(loadScripts);

function openReview(script: Script) {
  selectedScriptId.value = script.id;
  actionError.value = "";
  showRejectForm.value = false;
  rejectReason.value = "";
  reviewOpen.value = true;
}

async function openRejectForm() {
  actionError.value = "";
  showRejectForm.value = true;
  await nextTick();
  rejectInput.value?.focus();
}

async function cancelReject() {
  showRejectForm.value = false;
  actionError.value = "";
  await nextTick();
  closeButton.value?.focus();
}

async function handleAction(action: ScriptAction) {
  const script = selectedScript.value;
  if (!script || !waitingForApproval.value || pendingAction.value) return;

  const reason = rejectReason.value.trim();
  if (action === "reject" && !reason) return;

  pendingAction.value = action;
  actionError.value = "";
  try {
    const resp = await fetch(`/api/scripts/${script.id}/${action}`, {
      method: "POST",
      ...(action === "reject" && {
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ reason }),
      }),
    });
    if (resp.status === 401) {
      router.push("/login");
      return;
    }
    if (!resp.ok) {
      const body = await resp.json().catch(() => null);
      actionError.value = typeof body?.detail === "string" ? body.detail : `Couldn't ${action} the script.`;
      await loadScripts();
      return;
    }

    const result: ActionResult = await resp.json();
    script.state = result.state;
    script.reason = result.reason ?? result.error ?? null;
    if (result.state === "FAILED") {
      script.reason ??= "The script failed to run.";
    } else if (result.state === "APPROVED") {
      script.executed_sql = script.sql;
      message.success(result.rows ? `Script approved. ${result.rows.length} row(s) returned.` : "Script approved");
    } else {
      message.success(`Script ${result.state.toLowerCase()}`);
    }
    await loadScripts();
  } catch {
    actionError.value = "Couldn't confirm the result. Check the server connection and review the script state.";
    await loadScripts();
  } finally {
    pendingAction.value = null;
    if (!waitingForApproval.value) {
      await nextTick();
      closeButton.value?.focus();
    }
  }
}

function stateLabel(state: string) {
  if (state === "WAIT_FOR_APPROVAL") return "Awaiting approval";
  return state.charAt(0) + state.slice(1).toLowerCase();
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
    minWidth: 300,
    ellipsis: true,
    render: (row) => h("code", { class: "sql-preview" }, row.sql),
  },
  {
    title: "State",
    key: "state",
    width: 155,
    render: (row) =>
      h(
        NTag,
        { type: stateTagType(row.state), size: "small", bordered: false },
        { default: () => stateLabel(row.state) }
      ),
  },
  {
    title: "Prod",
    key: "prod_involved",
    width: 90,
    render: (row) =>
      row.prod_involved
        ? h(
            NTag,
            { type: "warning", size: "small", bordered: false },
            { default: () => "Prod" }
          )
        : null,
  },
  {
    title: "Created",
    key: "created_at",
    width: 190,
    render: (row) => row.created_at.replace("T", " ").split(".")[0],
  },
  {
    title: "Actions",
    key: "actions",
    width: 125,
    fixed: "right",
    render: (row) => {
      const waiting = row.state === "WAIT_FOR_APPROVAL";
      return h(
        NButton,
        {
          size: "small",
          type: waiting ? "primary" : "default",
          secondary: waiting,
          onClick: () => openReview(row),
        },
        { default: () => waiting ? "Review" : "View details" }
      );
    },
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
          :scroll-x="860"
        />
      </NCard>

      <NModal
        v-model:show="reviewOpen"
        transform-origin="center"
        :mask-closable="!pendingAction"
        :close-on-esc="!pendingAction"
      >
        <section
          class="script-review"
          role="dialog"
          aria-modal="true"
          aria-labelledby="script-review-title"
          :aria-busy="!!pendingAction"
        >
          <template v-if="selectedScript">
            <header class="review-header">
              <div>
                <h2 id="script-review-title">{{ waitingForApproval ? "Review script" : "Script details" }}</h2>
                <div class="review-meta">
                  <NTag :type="stateTagType(selectedScript.state)" size="small" :bordered="false">
                    {{ stateLabel(selectedScript.state) }}
                  </NTag>
                  <NTag v-if="selectedScript.prod_involved" type="warning" size="small" :bordered="false">
                    Production
                  </NTag>
                  <time :datetime="selectedScript.created_at">
                    {{ selectedScript.created_at.replace("T", " ").split(".")[0] }}
                  </time>
                </div>
              </div>
              <button
                ref="closeButton"
                class="review-close"
                type="button"
                aria-label="Close script review"
                :disabled="!!pendingAction"
                @click="reviewOpen = false"
              >
                <span aria-hidden="true">×</span>
              </button>
            </header>

            <NAlert v-if="actionError" class="review-error" type="error" role="alert">
              {{ actionError }}
            </NAlert>
            <div class="review-body" tabindex="0" role="region" aria-label="Script details">
              <NAlert v-if="selectedScript.prod_involved && waitingForApproval" type="warning" :show-icon="false">
                Approval runs this SQL on a production connection.
              </NAlert>
              <NAlert v-if="selectedScript.reason" :type="selectedScript.state === 'FAILED' ? 'error' : 'default'">
                {{ selectedScript.reason }}
              </NAlert>
              <div>
                <h3>{{ selectedScript.executed_sql === selectedScript.sql ? "Executed SQL" : "Submitted SQL" }}</h3>
                <pre class="review-sql"><code>{{ selectedScript.sql }}</code></pre>
              </div>
              <div v-if="selectedScript.executed_sql && selectedScript.executed_sql !== selectedScript.sql">
                <h3>Executed SQL</h3>
                <pre class="review-sql"><code>{{ selectedScript.executed_sql }}</code></pre>
              </div>
              <label v-if="waitingForApproval && showRejectForm" class="reject-reason">
                Reason for rejecting
                <textarea
                  ref="rejectInput"
                  v-model="rejectReason"
                  rows="3"
                  :disabled="!!pendingAction"
                />
              </label>
            </div>

            <footer v-if="waitingForApproval" class="review-footer">
              <template v-if="showRejectForm">
                <NButton :disabled="!!pendingAction" @click="cancelReject">Back to review</NButton>
                <NButton
                  type="error"
                  :loading="pendingAction === 'reject'"
                  :disabled="!rejectReason.trim() || !!pendingAction"
                  @click="handleAction('reject')"
                >
                  Reject script
                </NButton>
              </template>
              <template v-else>
                <div class="review-alternatives">
                  <NButton :disabled="!!pendingAction" @click="openRejectForm">Reject…</NButton>
                  <NButton
                    quaternary
                    :loading="pendingAction === 'ignore'"
                    :disabled="!!pendingAction"
                    @click="handleAction('ignore')"
                  >
                    Ignore
                  </NButton>
                </div>
                <NButton
                  type="primary"
                  :loading="pendingAction === 'approve'"
                  :disabled="!!pendingAction"
                  @click="handleAction('approve')"
                >
                  Approve and run
                </NButton>
              </template>
            </footer>
          </template>
        </section>
      </NModal>
    </NLayoutContent>
  </NLayout>
</template>

<style scoped>
:deep(.sql-preview),
.review-sql code {
  font-family: ui-monospace, "SF Mono", Consolas, monospace;
}

.script-review {
  display: flex;
  flex-direction: column;
  width: min(920px, calc(100% - 24px));
  max-height: calc(100dvh - 32px);
  overflow: hidden;
  border: 1px solid #dbe1e9;
  border-radius: 12px;
  background: #fff;
  color: #202a38;
  box-shadow: 0 18px 60px rgb(18 31 48 / 25%);
}

.review-header,
.review-footer {
  display: flex;
  justify-content: space-between;
  gap: 12px;
  padding: 18px 24px;
}

.review-header {
  align-items: flex-start;
  border-bottom: 1px solid #e6eaf0;
}

.review-header h2 {
  margin: 0 0 8px;
  font-size: 22px;
  line-height: 1.3;
}

.review-meta,
.review-alternatives {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}

.review-meta time {
  color: #586578;
  font-size: 13px;
}

.review-close {
  flex: none;
  width: 34px;
  height: 34px;
  border: 0;
  border-radius: 6px;
  background: transparent;
  color: #435269;
  font: inherit;
  font-size: 25px;
  line-height: 1;
  cursor: pointer;
}

.review-close:hover:not(:disabled) {
  background: #eef2f6;
}

.review-close:disabled {
  opacity: 0.45;
  cursor: default;
}

.review-body {
  display: grid;
  align-content: start;
  gap: 16px;
  min-height: 0;
  overflow: auto;
  padding: 18px 24px 24px;
  overscroll-behavior: contain;
}

.review-close:focus-visible,
.review-body:focus-visible,
.reject-reason textarea:focus-visible {
  outline: 2px solid #187b55;
  outline-offset: -2px;
}

.review-body h3 {
  margin: 0 0 8px;
  font-size: 14px;
  font-weight: 600;
}

.review-sql {
  margin: 0;
  padding: 16px 18px;
  border-radius: 8px;
  background: #182332;
  color: #edf4fb;
  font-size: 13px;
  line-height: 1.65;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  tab-size: 4;
}

.review-error {
  margin: 16px 24px 0;
}

.reject-reason {
  display: grid;
  gap: 6px;
  font-weight: 600;
}

.reject-reason textarea {
  resize: vertical;
  padding: 8px 10px;
  border: 1px solid #c5ceda;
  border-radius: 6px;
  color: inherit;
  font: inherit;
  font-weight: 400;
}

.review-footer {
  flex-wrap: wrap;
  align-items: center;
  border-top: 1px solid #e6eaf0;
  background: #f6f8fb;
}

@media (max-width: 520px) {
  .review-header,
  .review-body,
  .review-footer {
    padding-right: 14px;
    padding-left: 14px;
  }

  .review-sql {
    padding: 12px;
  }
}
</style>
