<script setup lang="ts">
import { computed, h, nextTick, onMounted, onUnmounted, ref, watch } from "vue";
import { useRouter } from "vue-router";
import {
  NAlert,
  NButton,
  NCard,
  NDataTable,
  NLayout,
  NLayoutContent,
  NModal,
  NTag,
  useMessage,
  type DataTableColumns,
} from "naive-ui";

interface ApprovalBase {
  id: string;
  state: string;
  reason: string | null;
  prod_involved: boolean;
  created_at: string;
}

interface Script extends ApprovalBase {
  kind: "database";
  connection_names: string[];
  sql: string;
  executed_sql: string | null;
}

interface NacosProposal extends ApprovalBase {
  kind: "nacos";
  connection_id: string;
  connection_name: string;
  namespace_id: string;
  namespace_name: string;
  group: string;
  data_id: string;
  token_id: string;
  deadline_at: string;
  completed_at: string | null;
}

type Approval = Script | NacosProposal;
type ApprovalAction = "approve" | "reject" | "ignore";
type ApprovalDetail = (Script | (NacosProposal & { diff?: string[]; publish_available?: boolean })) & {
  available_actions: ApprovalAction[];
};

interface ActionResult {
  state: string;
  reason?: string;
  error?: string;
  rows?: unknown[];
}

const router = useRouter();
const message = useMessage();

const approvals = ref<Approval[]>([]);
const loading = ref(false);
const reviewOpen = ref(false);
const selectedId = ref<string | null>(null);
const selected = computed(() => approvals.value.find((row) => row.id === selectedId.value));
const selectedNacos = computed(() => selected.value?.kind === "nacos" ? selected.value : null);
const detail = ref<ApprovalDetail | null>(null);
const selectedScript = computed(() => detail.value?.kind === "database" ? detail.value : null);
const availableActions = computed(() => detail.value?.available_actions ?? []);
const waitingForApproval = computed(() => selected.value?.state === "WAIT_FOR_APPROVAL");
const pendingAction = ref<ApprovalAction | null>(null);
const actionError = ref("");
const showRejectForm = ref(false);
const rejectReason = ref("");
const rejectInput = ref<HTMLTextAreaElement | null>(null);
const closeButton = ref<HTMLButtonElement | null>(null);
const diff = ref<string[] | null>(null);
const diffError = ref("");
const detailError = ref("");
const publishAvailable = ref<boolean | null>(null);
const showWhitespace = ref(false);
let refreshTimer: number | undefined;
let listVersion = 0;
let polling = false;

async function loadApprovals(background = false) {
  const publishing = selectedNacos.value && pendingAction.value === "approve";
  if (background && (loading.value || polling || (pendingAction.value && !publishing))) return;
  const version = ++listVersion;
  if (background) polling = true;
  else loading.value = true;
  try {
    const resp = await fetch("/api/approvals");
    if (version !== listVersion) return;
    if (resp.status === 401) {
      router.push("/login");
      return;
    }
    if (!resp.ok) throw new Error("Approvals unavailable");
    const rows = await resp.json();
    if (version === listVersion) approvals.value = rows;
  } catch {
    if (!background) message.error("Couldn't load approvals. Check the server connection and try again.");
  } finally {
    if (background) polling = false;
    if (version === listVersion) loading.value = false;
  }
}

onMounted(() => {
  void loadApprovals();
  refreshTimer = window.setInterval(() => void loadApprovals(true), 2000);
});
onUnmounted(() => window.clearInterval(refreshTimer));

watch([reviewOpen, selectedId, () => selected.value?.state], async ([open, id, state], _, onCleanup) => {
  detail.value = null;
  detailError.value = "";
  diff.value = null;
  diffError.value = "";
  publishAvailable.value = null;
  if (!open || !id || !state) return;
  const request = new AbortController();
  onCleanup(() => request.abort());
  try {
    const resp = await fetch(`/api/approvals/${id}`, { signal: request.signal });
    if (resp.status === 401) {
      router.push("/login");
      return;
    }
    if (!resp.ok) throw new Error("Approval details unavailable");
    const proposal: ApprovalDetail = await resp.json();
    if (request.signal.aborted) return;
    detail.value = proposal;
    if (proposal.kind === "nacos" && proposal.state === "WAIT_FOR_APPROVAL") {
      diff.value = proposal.diff ?? null;
      publishAvailable.value = proposal.publish_available === true;
      if (diff.value === null) diffError.value = "The content diff is unavailable.";
    }
    if (proposal.state !== state) await loadApprovals();
  } catch {
    if (!request.signal.aborted) detailError.value = "Couldn't load the approval details. Reopen the review to try again.";
  }
});

function openReview(approval: Approval) {
  selectedId.value = approval.id;
  actionError.value = "";
  showRejectForm.value = false;
  showWhitespace.value = false;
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

async function handleAction(action: ApprovalAction) {
  const approval = selected.value;
  if (!approval || !waitingForApproval.value || pendingAction.value || !availableActions.value.includes(action)) return;

  const reason = rejectReason.value.trim();
  const rejectScript = approval.kind === "database" && action === "reject";
  if (rejectScript && !reason) return;

  pendingAction.value = action;
  actionError.value = "";
  try {
    const resp = await fetch(`/api/approvals/${approval.id}/decision`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, ...(rejectScript && { reason }) }),
    });
    if (resp.status === 401) {
      router.push("/login");
      return;
    }
    if (!resp.ok) {
      const body = await resp.json().catch(() => null);
      actionError.value = typeof body?.detail === "string" ? body.detail : `Couldn't ${action} the approval.`;
      await loadApprovals();
      return;
    }

    const result: ActionResult = await resp.json();
    const current = selected.value;
    if (current?.id === approval.id && (result.state !== "PUBLISHING" || waitingForApproval.value)) {
      current.state = result.state;
      current.reason = result.reason ?? result.error ?? null;
    }
    if (current?.kind === "database" && result.state === "FAILED") {
      current.reason ??= "The script failed to run.";
    } else if (current?.kind === "database" && result.state === "APPROVED") {
      current.executed_sql = current.sql;
      message.success(result.rows ? `Script approved. ${result.rows.length} row(s) returned.` : "Script approved");
    } else if (approval.kind === "nacos" && result.state === "PUBLISHING") {
      message.info("Nacos publish in progress.");
    } else if (approval.kind === "nacos" && ["FAILED", "STALE", "OUTCOME_UNKNOWN"].includes(result.state)) {
      message.warning(`Nacos proposal ${stateLabel(result.state).toLowerCase()}.`);
    } else {
      message.success(`${approval.kind === "nacos" ? "Proposal" : "Script"} ${result.state.toLowerCase()}`);
    }
    await loadApprovals();
  } catch {
    actionError.value = "Couldn't confirm the result. Check the server connection and review the current state.";
    await loadApprovals();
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
  return state.charAt(0) + state.slice(1).toLowerCase().replace(/_/g, " ");
}

const nacosReasons: Record<string, string> = {
  TARGET_CHANGED: "The saved connection or namespace selection changed.",
  TOKEN_REVOKED: "The submitting token was revoked.",
  DEADLINE: "The review deadline passed.",
  CALL_CANCELLED: "The submitting MCP call was cancelled.",
  RESTART: "The service restarted before the proposal was resolved.",
  REVIEW_UNAVAILABLE: "The review content was unavailable.",
  PUBLISH_UNAVAILABLE: "Publishing is unavailable for this Nacos Console or config. Use Test in Connections to check the endpoint.",
  CONFIG_MISSING: "The final read found that the config was missing.",
  BASELINE_MISMATCH: "The Nacos config no longer matches the reviewed baseline.",
  READ_FAILED: "The final read could not be completed or validated.",
  PUBLISH_NOT_SENT: "No connection was available to send the publish request.",
  PUBLISH_REJECTED: "Nacos rejected the publish request.",
  PUBLISH_UNCONFIRMED: "The service could not confirm the result. Check the current config and Nacos history.",
};

function formatTime(time: string) {
  return time.replace("T", " ").split(".")[0];
}

const diffLines = computed(() => diff.value?.map((line) => {
  if (line.startsWith("@@")) return { kind: "hunk", text: line.trimEnd(), ending: "" };
  const kind = line.startsWith("+") ? "added" : line.startsWith("-") ? "removed" : "context";
  const ending = line.endsWith("\r\n") ? "CRLF" : line.endsWith("\n") ? "LF" : line.endsWith("\r") ? "CR" : "";
  const text = line.replace(/[\r\n]+$/, "");
  const visible = showWhitespace.value ? text[0] + text.slice(1).replace(/ /g, "·").replace(/\t/g, "→") : text;
  return { kind, text: visible, ending };
}));

function stateTagType(state: string): "warning" | "success" | "error" | "default" {
  switch (state) {
    case "WAIT_FOR_APPROVAL":
    case "PUBLISHING":
    case "STALE":
    case "OUTCOME_UNKNOWN":
      return "warning";
    case "APPROVED":
    case "PUBLISHED":
      return "success";
    case "REJECTED":
    case "FAILED":
      return "error";
    default:
      return "default";
  }
}

const columns: DataTableColumns<Approval> = [
  {
    title: "Type",
    key: "kind",
    width: 155,
    render: (row) => row.kind === "nacos" ? "Nacos config" : "Database script",
  },
  {
    title: "Target",
    key: "target",
    minWidth: 300,
    ellipsis: true,
    render: (row) => row.kind === "nacos"
      ? h("div", [
          h("code", row.data_id),
          h("div", { class: "target-secondary" }, `${row.connection_name} / ${row.namespace_name} / ${row.group}`),
        ])
      : h("div", [
          h("div", row.connection_names.join(", ")),
          h("code", { class: "target-secondary" }, row.sql),
        ]),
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
    render: (row) => formatTime(row.created_at),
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
    <NLayoutContent style="padding: 24px; max-width: 1400px; margin: 0 auto">
      <NCard title="Approvals">
        <NDataTable
          :columns="columns"
          :data="approvals"
          :loading="loading"
          :row-key="(row: Approval) => row.id"
          :scroll-x="1015"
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
          aria-labelledby="approval-review-title"
          :aria-busy="!!pendingAction"
        >
          <template v-if="selected">
            <header class="review-header">
              <div>
                <h2 id="approval-review-title">
                  {{ selectedNacos
                    ? (waitingForApproval ? "Review Nacos proposal" : "Nacos proposal details")
                    : (waitingForApproval ? "Review script" : "Script details") }}
                </h2>
                <div class="review-meta">
                  <NTag :type="stateTagType(selected.state)" size="small" :bordered="false">
                    {{ stateLabel(selected.state) }}
                  </NTag>
                  <NTag v-if="selected.prod_involved" type="warning" size="small" :bordered="false">
                    Production
                  </NTag>
                  <time :datetime="selected.created_at">
                    {{ formatTime(selected.created_at) }}
                  </time>
                </div>
              </div>
              <button
                ref="closeButton"
                class="review-close"
                type="button"
                aria-label="Close review"
                :disabled="!!pendingAction"
                @click="reviewOpen = false"
              >
                <span aria-hidden="true">×</span>
              </button>
            </header>

            <NAlert v-if="actionError" class="review-error" type="error" role="alert">
              {{ actionError }}
            </NAlert>
            <div class="review-body" tabindex="0" role="region" aria-label="Approval details">
              <NAlert v-if="detailError" type="error" role="alert">{{ detailError }}</NAlert>
              <p v-else-if="!detail" role="status">Loading approval details…</p>
              <template v-else-if="selectedNacos">
                <dl class="nacos-target">
                  <div><dt>Proposal ID</dt><dd><code>{{ selectedNacos.id }}</code></dd></div>
                  <div>
                    <dt>Connection</dt>
                    <dd>{{ selectedNacos.connection_name }} <code>{{ selectedNacos.connection_id }}</code></dd>
                  </div>
                  <div>
                    <dt>Namespace</dt>
                    <dd>{{ selectedNacos.namespace_name }} <code>{{ selectedNacos.namespace_id }}</code></dd>
                  </div>
                  <div><dt>Group</dt><dd><code>{{ selectedNacos.group }}</code></dd></div>
                  <div><dt>Data ID</dt><dd><code>{{ selectedNacos.data_id }}</code></dd></div>
                  <div><dt>Submitting token</dt><dd><code>{{ selectedNacos.token_id }}</code></dd></div>
                  <div>
                    <dt>Review deadline</dt>
                    <dd><time :datetime="selectedNacos.deadline_at">{{ formatTime(selectedNacos.deadline_at) }}</time></dd>
                  </div>
                  <div v-if="selectedNacos.completed_at">
                    <dt>Completed</dt>
                    <dd><time :datetime="selectedNacos.completed_at">{{ formatTime(selectedNacos.completed_at) }}</time></dd>
                  </div>
                </dl>
                <NAlert v-if="selectedNacos.reason" :type="selectedNacos.state === 'FAILED' ? 'error' : 'default'">
                  {{ nacosReasons[selectedNacos.reason] ?? selectedNacos.reason }}
                </NAlert>
                <template v-if="waitingForApproval">
                  <NAlert v-if="publishAvailable === false" type="warning" :show-icon="false">
                    This review is unavailable. Read the config again and submit a new proposal.
                  </NAlert>
                  <NAlert v-else type="warning" :show-icon="false">
                    If a config is deleted between the final read and publish, stock Nacos can recreate it.
                    If a replacement with the same digest appears in that window, Nacos can update the replacement.
                  </NAlert>
                  <section aria-labelledby="nacos-diff-title">
                    <div class="diff-heading">
                      <h3 id="nacos-diff-title">Content diff</h3>
                      <label v-if="diffLines?.length"><input v-model="showWhitespace" type="checkbox" /> Show whitespace</label>
                    </div>
                    <NAlert v-if="diffError" type="error">{{ diffError }}</NAlert>
                    <div v-else-if="diffLines?.length" class="content-diff">
                      <div v-for="(line, index) in diffLines" :key="index" :class="`diff-${line.kind}`">
                        <code>{{ line.text }}</code><span
                          v-if="line.kind === 'added' || line.kind === 'removed'"
                          class="line-ending"
                        >{{ line.ending || "No line ending" }}</span>
                      </div>
                    </div>
                    <p v-else-if="diffLines">The proposed content is identical.</p>
                    <p v-else role="status">Loading content diff…</p>
                  </section>
                </template>
              </template>
              <template v-else-if="selectedScript">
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
              </template>
            </div>

            <footer v-if="waitingForApproval" class="review-footer">
              <template v-if="selectedNacos">
                <div class="review-alternatives">
                  <NButton :loading="pendingAction === 'reject'" :disabled="!!pendingAction || !availableActions.includes('reject')" @click="handleAction('reject')">
                    Reject
                  </NButton>
                  <NButton quaternary :loading="pendingAction === 'ignore'" :disabled="!!pendingAction || !availableActions.includes('ignore')" @click="handleAction('ignore')">
                    Ignore
                  </NButton>
                </div>
                <NButton
                  type="primary"
                  :loading="pendingAction === 'approve'"
                  :disabled="!!pendingAction || !availableActions.includes('approve') || diff === null"
                  @click="handleAction('approve')"
                >
                  Approve and publish
                </NButton>
              </template>
              <template v-else-if="showRejectForm">
                <NButton :disabled="!!pendingAction" @click="cancelReject">Back to review</NButton>
                <NButton
                  type="error"
                  :loading="pendingAction === 'reject'"
                  :disabled="!rejectReason.trim() || !!pendingAction || !availableActions.includes('reject')"
                  @click="handleAction('reject')"
                >
                  Reject script
                </NButton>
              </template>
              <template v-else>
                <div class="review-alternatives">
                  <NButton :disabled="!!pendingAction || !availableActions.includes('reject')" @click="openRejectForm">Reject…</NButton>
                  <NButton
                    quaternary
                    :loading="pendingAction === 'ignore'"
                    :disabled="!!pendingAction || !availableActions.includes('ignore')"
                    @click="handleAction('ignore')"
                  >
                    Ignore
                  </NButton>
                </div>
                <NButton
                  type="primary"
                  :loading="pendingAction === 'approve'"
                  :disabled="!!pendingAction || !availableActions.includes('approve')"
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
.review-sql code,
.content-diff code,
.nacos-target code {
  font-family: ui-monospace, "SF Mono", Consolas, monospace;
}

:deep(.target-secondary) {
  color: #586578;
  font-size: 13px;
}

.nacos-target {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(225px, 1fr));
  gap: 12px 24px;
  margin: 0;
}

.nacos-target dt {
  color: #586578;
  font-size: 13px;
}

.nacos-target dd {
  margin: 2px 0 0;
  overflow-wrap: anywhere;
}

.nacos-target dd > code {
  display: block;
}

.diff-heading {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  align-items: baseline;
  gap: 8px 12px;
}

.content-diff {
  border: 1px solid #dbe1e9;
  border-radius: 8px;
  overflow: hidden;
  font-size: 13px;
  line-height: 1.65;
}

.content-diff > div {
  padding: 2px 12px;
}

.content-diff code {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
  tab-size: 4;
}

.diff-hunk {
  background: #eef2f6;
  color: #435269;
}

.diff-removed {
  background: #fcebed;
  color: #7e2433;
}

.diff-added {
  background: #e7f5ec;
  color: #215237;
}

.line-ending {
  margin-inline-start: 10px;
  color: #586578;
  font-size: 11px;
  user-select: none;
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
