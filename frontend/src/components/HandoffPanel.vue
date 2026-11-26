<script setup lang="ts">
import Icon from "./Icon.vue";
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { request as apiRequest, ApiError } from "../api/client.mjs";

type EventItem = {
  event_id: string;
  version: number;
  actor_id: string;
  action: string;
  content: string;
  created_at: string;
};
type Case = {
  case_id: string;
  thread_id: string;
  status: string;
  control_mode: string;
  version: number;
  requester_id: string;
  assignee_id: string | null;
  lease_until: string | null;
  overdue: boolean;
  summary: {
    issue: string;
    latest_question: string;
    last_answer: string;
    evidence_notice: string;
    citations: { filename: string; snippet: string }[];
  };
  events?: EventItem[];
  next_cursor?: number | null;
};
const props = defineProps<{
  token: string;
  kb: string;
  thread?: string;
  userId: string;
  canHandle: boolean;
  queue?: boolean;
}>();
const emit = defineEmits<{ control: [mode: string]; busy: [value: boolean] }>();
const selected = ref<Case | null>(null),
  cases = ref<Case[]>([]),
  cursor = ref<string | null>(null);
const statusFilter = ref("all");
const visibleCases = computed(() =>
  cases.value.filter(
    (item) =>
      statusFilter.value === "all" || item.status === statusFilter.value,
  ),
);
const error = ref(""),
  text = ref(""),
  consent = ref(false),
  working = ref(false),
  loading = ref(false),
  control = ref("ai");
const pending = ref<{ path: string; body: Record<string, unknown> } | null>(
  null,
);
const abort = new AbortController();
let alive = true;
let generation = 0;
const base = () => `/api/knowledge-bases/${props.kb}`;
const labels: Record<string, string> = {
  ai: "AI处理",
  waiting: "等待人工",
  human: "人工处理中",
  closed: "已结案",
  request: "提交交接",
  claim: "认领 / 续期",
  reply: "消息",
  close: "结案",
  reopen: "重开",
  resume_ai: "恢复AI",
};
const own = computed(() => selected.value?.requester_id === props.userId);
const assigned = computed(
  () => props.canHandle && selected.value?.assignee_id === props.userId,
);
const date = (value: string | null) =>
  value ? new Date(value).toLocaleString("zh-CN", { hour12: false }) : "—";

async function request(path: string, method = "GET", body?: unknown) {
  const epoch = generation;
  try {
    return await apiRequest(path, {
      method,
      token: props.token,
      json: body,
      signal: abort.signal,
      isCurrent: () => alive && epoch === generation,
    });
  } catch (error) {
    if (error instanceof ApiError) {
      if ([401, 403, 404].includes(error.status)) {
        selected.value = null;
        cases.value = [];
        text.value = "";
        control.value = "unavailable";
        emit("control", "unavailable");
      }
      if (error.status > 0 && error.status < 500) pending.value = null;
      error.message = error.code + "：" + error.message;
    }
    throw error;
  }
}
async function refresh(more = false) {
  if (working.value || loading.value || pending.value) return;
  loading.value = true;
  const epoch = generation;
  try {
    if (props.queue) {
      const data = await request(
        base() +
          "/handoffs" +
          (more && cursor.value ? "?after=" + cursor.value : ""),
      );
      if (!alive || epoch !== generation) return;
      cases.value = more ? [...cases.value, ...data.cases] : data.cases;
      cursor.value = data.next_cursor;
      if (selected.value) await open(selected.value.case_id, epoch);
    } else if (props.thread) {
      const data = await request(
        base() + `/conversations/${props.thread}/handoff`,
      );
      if (!alive || epoch !== generation) return;
      control.value = data.control_mode;
      emit("control", control.value);
      if (data.handoff) await open(data.handoff.case_id, epoch);
      else selected.value = null;
    }
  } catch (e) {
    if (alive && epoch === generation)
      error.value = e instanceof Error ? e.message : "读取失败";
  } finally {
    loading.value = false;
  }
}
async function open(id: string, epoch = generation) {
  try {
    const data = await request(base() + "/handoffs/" + id);
    if (alive && epoch === generation) {
      selected.value = data;
      if (!props.queue) {
        control.value = data.control_mode;
        emit("control", control.value);
      }
    }
  } catch (e) {
    if (alive) error.value = e instanceof Error ? e.message : "读取失败";
  }
}
async function moreEvents() {
  if (!selected.value?.next_cursor) return;
  const current = selected.value;
  try {
    const data = await request(
      base() + `/handoffs/${current.case_id}?after=${current.next_cursor}`,
    );
    if (selected.value?.case_id === current.case_id)
      selected.value = {
        ...data,
        events: [...(current.events || []), ...data.events],
      };
  } catch (e) {
    error.value = e instanceof Error ? e.message : "读取失败";
  }
}
async function submit(action = "request") {
  if (working.value || loading.value) return;
  if (!pending.value) {
    if (
      action === "request" &&
      (!consent.value || !text.value.trim() || !props.thread)
    )
      return;
    if (["reply", "close"].includes(action) && !text.value.trim()) {
      error.value = "请填写回复或结案内容。";
      return;
    }
    pending.value = {
      path:
        action === "request"
          ? base() + `/conversations/${props.thread}/handoff`
          : base() + `/handoffs/${selected.value!.case_id}/actions`,
      body: {
        request_key: crypto.randomUUID().replaceAll("-", ""),
        content: text.value.trim(),
        ...(action === "request"
          ? {}
          : { action, expected_version: selected.value!.version }),
      },
    };
  }
  working.value = true;
  emit("busy", true);
  error.value = "";
  try {
    const saved = pending.value!;
    const data = await request(saved.path, "POST", saved.body);
    if (!alive) return;
    selected.value = data;
    cases.value = cases.value.map((item) =>
      item.case_id === data.case_id ? data : item,
    );
    pending.value = null;
    text.value = "";
    consent.value = false;
    if (!props.queue) {
      control.value = data.control_mode;
      emit("control", control.value);
    }
    await open(data.case_id);
  } catch (e) {
    if (alive) error.value = e instanceof Error ? e.message : "操作失败";
  } finally {
    working.value = false;
    emit("busy", !!pending.value);
  }
}
watch(
  () => [props.kb, props.thread, props.queue],
  () => {
    generation++;
    selected.value = null;
    cases.value = [];
    cursor.value = null;
    error.value = "";
    text.value = "";
    consent.value = false;
    pending.value = null;
    control.value = "ai";
    void refresh();
  },
  { immediate: true },
);
const poll = setInterval(() => {
  if (!working.value && !pending.value) void refresh();
}, 5000);
onBeforeUnmount(() => {
  alive = false;
  abort.abort();
  clearInterval(poll);
  emit("busy", false);
});
</script>

<template>
  <section
    class="business-page human-panel"
    :class="{ 'queue-workspace': queue, 'embedded-human': !queue }"
    :aria-label="queue ? '人工处理队列' : '人工服务'"
  >
    <header class="work-heading">
      <div>
        <h3>{{ queue ? "人工处理队列" : "人工服务" }}</h3>
        <p v-if="queue">处理成员主动交接的问题，认领后回复并跟进。</p>
      </div>
      <button
        class="secondary-button"
        :disabled="working || loading || !!pending"
        @click="refresh()"
      >
        <Icon name="refresh" />刷新状态
      </button>
    </header>
    <p v-if="error" role="alert" class="work-notice is-error">{{ error }}</p>
    <div v-if="pending" role="status" class="work-notice is-warning">
      操作结果尚未确认，请用原操作重试。<button
        class="secondary-button"
        :disabled="working"
        @click="submit()"
      >
        重试原操作
      </button>
    </div>
    <div class="handoff-layout" :class="{ 'has-queue': queue }">
      <aside v-if="queue" class="work-card handoff-directory">
        <div class="work-heading">
          <h3>交接事项</h3>
          <span class="work-count">{{ cases.length }}</span>
        </div>
        <label class="queue-filter"
          >筛选已加载的 {{ cases.length }} 个事项<select
            v-model="statusFilter"
            :disabled="working || !!pending"
          >
            <option value="all">全部状态</option>
            <option value="waiting">等待人工</option>
            <option value="human">人工处理中</option>
            <option value="closed">已结案</option>
          </select></label
        >
        <div class="case-list">
          <button
            v-for="item in visibleCases"
            :key="item.case_id"
            :disabled="working || loading || !!pending"
            :aria-pressed="selected?.case_id === item.case_id"
            @click="open(item.case_id)"
          >
            <div class="work-heading">
              <span
                class="work-status"
                :class="
                  item.status === 'closed'
                    ? 'is-success'
                    : item.status === 'waiting'
                      ? 'is-warning'
                      : 'is-primary'
                "
                >{{ labels[item.status] || item.status }}</span
              ><small v-if="item.overdue" class="is-warning-text"
                >等待超时</small
              >
            </div>
            <strong>{{ item.summary.issue }}</strong
            ><small
              >{{ item.requester_id }} ·
              {{ item.assignee_id || "未认领" }}</small
            >
          </button>
        </div>
        <div v-if="!visibleCases.length && !loading" class="work-empty">
          <Icon name="headset" />
          <p>暂无符合筛选条件的事项。</p>
        </div>
        <p v-if="loading" class="work-hint" role="status">正在读取事项…</p>
        <button
          v-if="cursor"
          :disabled="loading || working || !!pending"
          class="text-button"
          @click="refresh(true)"
        >
          加载更多事项
        </button>
        <p class="work-hint queue-privacy">
          <Icon name="lock" />仅展示成员同意交接的摘要与消息。
        </p>
      </aside>
      <div class="handoff-body" :class="{ 'work-card': queue }">
        <template v-if="selected">
          <header class="work-heading">
            <div>
              <h3>{{ selected.summary.issue }}</h3>
              <p>
                事项 {{ selected.case_id.slice(0, 8) }} · 修订
                {{ selected.version }}
              </p>
            </div>
            <span
              class="work-status"
              :class="
                selected.control_mode === 'closed'
                  ? 'is-success'
                  : selected.control_mode === 'waiting'
                    ? 'is-warning'
                    : 'is-primary'
              "
              >{{
                labels[selected.control_mode] || selected.control_mode
              }}</span
            >
          </header>
          <div class="handoff-ownership">
            <span
              ><Icon name="user" />{{ selected.assignee_id || "待认领" }}</span
            ><span v-if="selected.lease_until"
              >认领有效至 {{ date(selected.lease_until) }}</span
            ><button
              v-if="
                canHandle &&
                ['waiting', 'human'].includes(selected.control_mode)
              "
              class="secondary-button"
              :disabled="working || !!pending"
              @click="submit('claim')"
            >
              {{ assigned ? "续期认领" : "认领处理" }}
            </button>
          </div>
          <details class="work-disclosure handoff-summary" open>
            <summary>查看已授权交接摘要</summary>
            <dl class="work-facts">
              <div>
                <dt>事项 ID</dt>
                <dd class="copyable-id">{{ selected.case_id }}</dd>
              </div>
              <div>
                <dt>问题</dt>
                <dd>{{ selected.summary.issue }}</dd>
              </div>
              <div v-if="selected.summary.latest_question">
                <dt>最近提问</dt>
                <dd>{{ selected.summary.latest_question }}</dd>
              </div>
              <div v-if="selected.summary.last_answer">
                <dt>最近一次AI回答</dt>
                <dd>{{ selected.summary.last_answer }}</dd>
              </div>
            </dl>
            <blockquote
              v-for="(cite, index) in selected.summary.citations"
              :key="index"
            >
              <strong>{{ cite.filename }}</strong>
              <p>{{ cite.snippet }}</p>
            </blockquote>
            <p class="work-hint">{{ selected.summary.evidence_notice }}</p>
          </details>
          <section class="handoff-timeline" aria-label="处理记录">
            <h3>处理记录</h3>
            <article
              v-for="event in selected.events"
              :key="event.event_id"
              class="handoff-event"
              :class="{ 'is-reply': event.action === 'reply' }"
            >
              <span class="timeline-dot"></span>
              <div class="event-meta">
                <strong>{{ event.actor_id }}</strong
                ><span>{{ labels[event.action] || event.action }}</span
                ><time>{{ date(event.created_at) }}</time>
              </div>
              <p v-if="event.content">{{ event.content }}</p>
            </article>
            <button
              v-if="selected.next_cursor"
              class="text-button"
              @click="moreEvents"
            >
              加载后续记录
            </button>
          </section>
          <form
            v-if="
              ['waiting', 'human'].includes(selected.control_mode) &&
              (own || assigned)
            "
            class="human-reply-form"
            @submit.prevent="submit('reply')"
          >
            <label
              >补充说明 / 人工回复<textarea
                v-model="text"
                maxlength="4000"
                :disabled="working || !!pending"
                placeholder="填写回复，结案时请说明处理结论"
              ></textarea>
            </label>
            <div class="work-actions">
              <button
                class="primary-button"
                :disabled="working || !!pending || !text.trim()"
              >
                发送消息<Icon name="arrow" /></button
              ><button
                v-if="assigned"
                type="button"
                class="secondary-button"
                :disabled="working || !!pending || !text.trim()"
                @click="submit('close')"
              >
                回复并结案
              </button>
            </div>
          </form>
          <div
            v-if="own && selected.control_mode === 'closed'"
            class="human-actions"
          >
            <div class="work-actions">
              <button
                class="secondary-button"
                :disabled="working || !!pending"
                @click="submit('reopen')"
              >
                问题未解决，重开</button
              ><button
                class="primary-button"
                :disabled="working || !!pending"
                @click="submit('resume_ai')"
              >
                结束人工处理，恢复AI
              </button>
            </div>
            <p class="work-hint">人工记录保留，恢复后可继续向知识库提问。</p>
          </div>
        </template>
        <div v-else-if="queue" class="work-empty handoff-empty">
          <span class="empty-symbol"><Icon name="headset" /></span>
          <h3>选择一个交接事项</h3>
          <p>查看授权摘要与处理记录，认领后可回复。</p>
        </div>
        <form
          v-if="!queue && thread && control === 'ai'"
          class="handoff-form"
          @submit.prevent="submit()"
        >
          <label
            >需要人工处理的问题<textarea
              v-model="text"
              required
              maxlength="2000"
              :disabled="working || !!pending"
              placeholder="描述待确认事项，避免填写密码等敏感信息"
            ></textarea></label
          ><label class="consent"
            ><input
              v-model="consent"
              type="checkbox"
              required
              :disabled="working || !!pending"
            />同意将本问题、最近提问/回答及引用摘要交给本库已授权处理人员。</label
          ><button
            class="secondary-button"
            :disabled="working || !!pending || !consent || !text.trim()"
          >
            <Icon name="headset" />转人工并停止AI
          </button>
        </form>
        <div v-if="!queue && !thread" class="work-empty">
          <p>新建会话或先提问，即可申请人工协助。</p>
        </div>
      </div>
    </div>
  </section>
</template>
