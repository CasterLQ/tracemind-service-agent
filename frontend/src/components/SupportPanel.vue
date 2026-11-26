<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
import { onBeforeRouteLeave } from "vue-router";
import Icon from "./Icon.vue";
import { useSupport } from "../useSupport";
const props = defineProps<{ token: string }>();
const emit = defineEmits<{ activity: [busy: boolean]; unauthorized: [] }>();
const {
  run,
  recent,
  ticket,
  error,
  busy,
  libraries,
  submit,
  reply,
  action,
  restore,
  refresh,
} = useSupport(props.token, () => emit("unauthorized"));
const knowledgeBase = ref("");
const asset = ref("A102"),
  message = ref("A102设备一直报E07，帮我查原因并安排处理。"),
  supplement = ref("");
const labels: Record<string, string> = {
  pending: "待执行",
  running: "处理中",
  needs_input: "需要补充",
  awaiting_confirmation: "等待确认",
  completed: "已建单",
  answered: "已回答",
  failed: "未完成",
  cancelled: "已取消",
  interrupted: "执行中断",
};
onMounted(refresh);
watch(busy, (value) => emit("activity", value), { immediate: true });
onBeforeRouteLeave(() => {
  if (busy.value) return false;
  if (
    run.value &&
    ["pending", "running", "awaiting_confirmation"].includes(run.value.status)
  ) {
    return window.confirm(
      "当前服务事项仍在处理或等待确认。可返回工单助手，从历史运行中继续查看。现在离开吗？",
    );
  }
  return true;
});
onBeforeUnmount(() => emit("activity", false));
</script>
<template>
  <section class="business-page support-workspace" aria-label="服务助手">
    <p v-if="error" class="work-notice is-error" role="alert">{{ error }}</p>
    <div class="support-layout">
      <aside class="support-input-column">
        <section class="work-card">
          <header class="work-heading">
            <div>
              <h2>新建服务事项</h2>
              <p>查询设备与资料，准备处理方案。</p>
            </div>
            <Icon name="ticket" />
          </header>
          <form @submit.prevent="submit(message, asset, knowledgeBase)">
            <label
              >知识库<select v-model="knowledgeBase" required :disabled="busy">
                <option value="" disabled>请选择有权访问的知识库</option>
                <option
                  v-for="library in libraries"
                  :key="library.knowledge_base_id"
                  :value="library.knowledge_base_id"
                >
                  {{ library.name }}
                </option>
              </select></label
            >
            <label
              >设备编号<input
                v-model="asset"
                maxlength="64"
                placeholder="填写设备编号，可后续补充"
                :disabled="busy"
            /></label>
            <p class="work-hint">
              A102 为合成演示设备。资料型号与版本须匹配设备档案。
            </p>
            <label
              >需要处理的问题<textarea
                v-model="message"
                maxlength="2000"
                required
                :disabled="busy"
                placeholder="描述故障现象和需要处理的事项"
              ></textarea>
            </label>
            <button
              class="primary-button full-width"
              :disabled="busy || !knowledgeBase"
            >
              {{ busy ? "处理中，请稍候…" : "查询并准备处理方案"
              }}<Icon name="arrow" />
            </button>
          </form>
        </section>
        <section class="work-card support-history">
          <header class="work-heading">
            <h2>最近业务记录</h2>
            <button
              class="icon-button"
              aria-label="刷新业务记录"
              :disabled="busy"
              @click="refresh"
            >
              <Icon name="refresh" />
            </button>
          </header>
          <div v-if="!recent.length" class="work-empty">
            <p>还没有服务事项。</p>
          </div>
          <div class="support-history-list">
            <button
              v-for="item in recent"
              :key="item.run_id"
              :disabled="busy"
              :aria-pressed="run?.run_id === item.run_id"
              @click="restore(item.run_id)"
            >
              <span
                class="work-status"
                :class="
                  item.status === 'completed'
                    ? 'is-success'
                    : item.status === 'awaiting_confirmation'
                      ? 'is-warning'
                      : item.status === 'failed'
                        ? 'is-error'
                        : 'is-neutral'
                "
                >{{ labels[item.status] || item.status }}</span
              ><strong>{{ item.message }}</strong
              ><small>{{ item.run_id.slice(0, 8) }}</small>
            </button>
          </div>
        </section>
      </aside>
      <div class="support-result-column">
        <div v-if="busy" class="work-card support-progress" role="status">
          <span class="status-dot"></span>
          <div>
            <strong>正在处理服务事项</strong>
            <p>核对设备信息并查找适用资料，请稍候。</p>
          </div>
        </div>
        <div v-if="!run && !busy" class="work-card work-empty support-empty">
          <span class="empty-symbol"><Icon name="ticket" /></span>
          <h3>开始处理一个服务事项</h3>
          <p>
            填写设备与问题后，查看知识依据和处理方案。创建工单前需要你的确认。
          </p>
        </div>
        <article v-if="run" class="work-card support-result" aria-live="polite">
          <header class="work-heading">
            <div>
              <h2>处理结果</h2>
              <p>运行 {{ run.run_id.slice(0, 8) }}</p>
            </div>
            <span
              class="work-status"
              :class="
                run.status === 'completed'
                  ? 'is-success'
                  : run.status === 'awaiting_confirmation'
                    ? 'is-warning'
                    : run.status === 'failed'
                      ? 'is-error'
                      : 'is-primary'
              "
              >{{ labels[run.status] || run.status }}</span
            >
          </header>
          <section v-if="ticket" class="ticket-receipt">
            <span class="receipt-symbol"><Icon name="check" /></span>
            <div>
              <h3>工单已创建</h3>
              <p class="receipt-id">{{ ticket.ticket_id }}</p>
              <p>
                当前状态 ·
                {{ ticket.status === "open" ? "待处理" : ticket.status }}
              </p>
              <p class="work-hint">执行回执已保存，后续派单由业务人员处理。</p>
            </div>
          </section>
          <h3 v-if="ticket" class="saved-proposal-heading">草稿生成时的方案</h3>
          <p v-if="run.data.answer" class="service-answer">
            {{ run.data.answer }}
          </p>
          <p v-if="run.data.error" class="work-notice is-error">
            {{ run.data.error }}
          </p>
          <section v-if="run.data.citations?.length" class="detail-section">
            <h3>
              知识依据<span class="work-count">{{
                run.data.citations.length
              }}</span>
            </h3>
            <div
              class="support-citation"
              v-for="cite in run.data.citations"
              :key="cite.chunk_id"
            >
              <Icon name="file" />
              <div>
                <strong>{{ cite.filename }}</strong>
                <p v-if="cite.section_path?.length">
                  {{ cite.section_path.join(" / ") }}
                </p>
                <small>{{ cite.chunk_id.slice(0, 8) }}</small>
              </div>
            </div>
          </section>
          <form
            v-if="run.status === 'needs_input'"
            class="detail-section"
            @submit.prevent="reply(asset, supplement)"
          >
            <h3>补充资料</h3>
            <label
              >补充信息<textarea
                v-model="supplement"
                maxlength="1000"
                :disabled="busy"
              ></textarea></label
            ><button class="secondary-button" :disabled="busy">
              提交补充信息
            </button>
          </form>
          <section
            v-if="run.action"
            class="ticket-draft"
            :class="{
              'awaiting-confirmation': run.action.status === 'pending',
            }"
          >
            <header class="work-heading">
              <div class="heading-with-icon">
                <Icon name="ticket" />
                <h3>
                  {{
                    run.action.status === "pending"
                      ? "待确认工单"
                      : "工单草稿记录"
                  }}
                </h3>
              </div>
              <span
                class="work-status"
                :class="
                  run.action.status === 'pending' ? 'is-warning' : 'is-neutral'
                "
                >{{
                  {
                    pending: "待确认",
                    executed: "已执行",
                    cancelled: "已取消",
                    expired: "已过期",
                  }[run.action.status] || run.action.status
                }}</span
              >
            </header>
            <dl class="work-facts">
              <div>
                <dt>设备</dt>
                <dd>
                  {{ run.action.payload.asset_code }} ·
                  {{ run.action.payload.model }}
                </dd>
              </div>
              <div>
                <dt>处理方案</dt>
                <dd>{{ run.action.payload.summary }}</dd>
              </div>
              <div>
                <dt>草稿有效期</dt>
                <dd>
                  {{ new Date(run.action.expires_at).toLocaleString("zh-CN") }}
                </dd>
              </div>
            </dl>
            <div v-if="run.action.status === 'pending'" class="work-actions">
              <button
                class="primary-button"
                :disabled="busy"
                @click="action(true)"
              >
                <Icon name="check" />确认创建工单</button
              ><button
                class="secondary-button"
                :disabled="busy"
                @click="action(false)"
              >
                取消草稿
              </button>
            </div>
          </section>
          <details class="work-disclosure service-execution">
            <summary>查看业务查询与工具记录</summary>
            <p class="work-hint">
              Chat 尝试 {{ run.chat_attempts }} · Embedding 尝试
              {{ run.embedding_attempts }} · 工具 {{ run.tool_calls }}
            </p>
            <pre v-if="run.data.observations?.length">{{
              JSON.stringify(run.data.observations, null, 2)
            }}</pre>
            <p v-else class="work-hint">暂无业务查询记录。</p>
          </details>
          <div class="work-actions">
            <button
              class="secondary-button"
              :disabled="busy"
              @click="restore(run.run_id)"
            >
              <Icon name="refresh" />刷新当前结果
            </button>
          </div>
        </article>
      </div>
    </div>
  </section>
</template>
