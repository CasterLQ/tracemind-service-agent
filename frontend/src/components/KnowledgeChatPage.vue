<script setup lang="ts">
import { toRefs } from "vue";
import { useKnowledgeContext } from "../useKnowledgeWorkbench";
import HandoffPanel from "./HandoffPanel.vue";
import Icon from "./Icon.vue";

const {
  active,
  token,
  selected,
  capability,
  control,
  readyCount,
  blocked,
  controlLabel,
  busy,
  question,
  mode,
  answer,
  thread,
  threads,
  messages,
  sourceText,
  feedbackComment,
  pending,
  queryModel,
  queryVersion,
  queryScopeInvalid,
  humanWorking,
  changedControl,
  ask,
  restore,
  newThread,
  citation,
  submitFeedback,
} = toRefs(useKnowledgeContext());
</script>

<template>
  <section class="business-page chat-workspace" aria-label="知识库问答">
    <div class="chat-main work-card">
      <header class="work-heading chat-heading">
        <div class="heading-with-icon">
          <span class="work-symbol"><Icon name="message" /></span>
          <div>
            <h2>{{ active?.name }}</h2>
            <p>知识库会话</p>
          </div>
        </div>
        <span
          class="work-status"
          :class="control === 'ai' ? 'is-success' : 'is-warning'"
          role="status"
          >{{ controlLabel[control] || control }}</span
        >
      </header>
      <div class="conversation-toolbar">
        <select
          :disabled="blocked || !!pending"
          :value="thread"
          aria-label="我的知识库会话"
          @change="restore(($event.target as HTMLSelectElement).value)"
        >
          <option value="" disabled>我的历史会话</option>
          <option
            v-for="item in threads"
            :key="item.thread_id"
            :value="item.thread_id"
          >
            {{ item.thread_id.slice(0, 8) }} ·
            {{ new Date(item.updated_at).toLocaleString("zh-CN") }}
          </option>
        </select>
        <button class="secondary-button" :disabled="blocked" @click="newThread">
          <Icon name="plus" />新建会话
        </button>
      </div>
      <details class="query-settings" open>
        <summary>检索范围</summary>
        <div class="work-form-grid">
          <label
            >查询资料型号<input
              v-model="queryModel"
              maxlength="128"
              placeholder="例如 MMU"
              :disabled="blocked || !!pending"
          /></label>
          <label
            >查询资料版本<input
              v-model="queryVersion"
              maxlength="64"
              placeholder="与型号成对填写"
              :disabled="blocked || !!pending"
          /></label>
        </div>
        <p class="work-hint" :class="{ 'is-error-text': queryScopeInvalid }">
          {{
            queryScopeInvalid
              ? "型号与版本须成对填写"
              : "留空检索通用资料，填写后精确匹配型号与版本。"
          }}
        </p>
      </details>
      <div class="conversation-messages" aria-live="polite">
        <div v-if="!messages.length" class="work-empty chat-welcome">
          <span class="empty-symbol"><Icon name="message" /></span>
          <h3>从一个问题开始</h3>
          <p>
            {{
              readyCount
                ? "询问操作步骤、技术参数或适用条件，回答后可核验依据。"
                : "先在资料与构建中接入资料，也可在下方申请人工协助。"
            }}
          </p>
        </div>
        <article
          v-for="message in messages"
          :key="message.message_id"
          class="conversation-message"
          :class="{ 'from-user': message.role === 'human' }"
        >
          <span class="message-avatar"
            ><Icon :name="message.role === 'human' ? 'user' : 'layers'"
          /></span>
          <div class="message-body">
            <strong>{{ message.role === "human" ? "我" : "知迹 · AI" }}</strong>
            <p>{{ message.content }}</p>
          </div>
        </article>
        <p v-if="busy" class="work-hint response-progress" role="status">
          <span class="status-dot"></span>正在处理，请稍候…
        </p>
      </div>
      <form class="question-composer" @submit.prevent="ask">
        <label class="sr-only" for="kb-question">知识库问题</label>
        <textarea
          id="kb-question"
          v-model="question"
          :disabled="blocked || !!pending || control !== 'ai'"
          :required="!pending"
          maxlength="8000"
          :placeholder="
            control === 'ai'
              ? '输入与此知识库有关的问题…'
              : '人工服务中，请在人工协助区补充消息。'
          "
        ></textarea>
        <div class="composer-actions">
          <select
            v-model="mode"
            aria-label="检索策略"
            :disabled="blocked || !!pending"
          >
            <option value="dense">语义检索</option>
            <option value="hybrid">混合检索</option>
            <option value="hybrid_rerank">混合检索＋重排</option>
            <option value="graph_hybrid">图谱增强检索</option>
          </select>
          <button
            class="primary-button"
            :disabled="
              blocked ||
              control !== 'ai' ||
              (!pending && (!question.trim() || queryScopeInvalid))
            "
          >
            {{ busy ? "处理中…" : pending ? "用原请求重试" : "发送问题"
            }}<Icon name="arrow" />
          </button>
        </div>
      </form>
      <details class="chat-handoff" :open="control !== 'ai'">
        <summary>
          <Icon name="headset" />人工协助<span
            v-if="control !== 'ai'"
            class="work-status is-warning"
            >{{ controlLabel[control] || control }}</span
          >
        </summary>
        <HandoffPanel
          :key="selected + ':' + thread"
          :token="token"
          :kb="selected"
          :thread="thread"
          :user-id="capability.user_id"
          :can-handle="capability.can_handle"
          @control="changedControl"
          @busy="humanWorking"
        />
      </details>
    </div>
    <aside class="chat-evidence work-card" aria-label="回答依据与反馈">
      <header class="work-heading">
        <div>
          <h2>回答依据</h2>
          <p>核验本轮回答使用的资料</p>
        </div>
        <span v-if="answer" class="work-count">{{
          answer.citations.length
        }}</span>
      </header>
      <div v-if="!answer" class="work-empty evidence-empty">
        <Icon name="file" />
        <h3>等待回答</h3>
        <p>提问后在这里查看引用、原文和反馈。</p>
      </div>
      <template v-else>
        <p
          v-if="answer.decision"
          class="work-notice"
          :class="{ 'is-warning': answer.decision.handoff_recommended }"
        >
          {{ answer.decision.message }}
        </p>
        <p
          v-if="answer.retrieval?.requested_mode === 'graph_hybrid'"
          class="work-hint"
        >
          本轮提供
          {{ answer.retrieval.graph_context_paths ?? 0 }} 条图谱路径。<span
            v-if="
              Array.isArray(answer.retrieval.fallback_reasons) &&
              answer.retrieval.fallback_reasons.length
            "
            >采用基础检索或原文证据继续回答，执行详情已保存在本轮记录中。</span
          >
        </p>
        <div v-if="!answer.citations.length" class="work-empty">
          <p>本轮没有可展示的原文引用。</p>
        </div>
        <article
          v-for="cite in answer.citations"
          :key="cite.chunk_id"
          class="evidence-source"
        >
          <div class="evidence-title">
            <Icon name="file" /><strong>{{ cite.filename }}</strong>
          </div>
          <p>{{ cite.snippet }}</p>
          <button
            class="text-button"
            :disabled="blocked"
            @click="citation(cite.chunk_id)"
          >
            核验原文<Icon name="arrow" />
          </button>
        </article>
        <details v-if="sourceText" class="work-disclosure" open>
          <summary>已核验原文</summary>
          <pre>{{ sourceText }}</pre>
        </details>
        <details class="answer-feedback work-disclosure">
          <summary>反馈此回答</summary>
          <p>提交后向本库管理员分享本题、回答摘要与反馈。</p>
          <label
            >补充说明<textarea
              v-model="feedbackComment"
              maxlength="2000"
              :disabled="blocked"
              placeholder="填写需要补充或修正的内容"
            ></textarea>
          </label>
          <div class="work-actions">
            <button
              type="button"
              class="secondary-button"
              :disabled="blocked"
              @click="submitFeedback('helpful')"
            >
              有帮助</button
            ><button
              type="button"
              class="secondary-button"
              :disabled="blocked"
              @click="submitFeedback('incorrect')"
            >
              内容有误</button
            ><button
              type="button"
              class="secondary-button"
              :disabled="blocked"
              @click="submitFeedback('missing')"
            >
              资料缺失
            </button>
          </div>
        </details>
      </template>
    </aside>
  </section>
</template>
