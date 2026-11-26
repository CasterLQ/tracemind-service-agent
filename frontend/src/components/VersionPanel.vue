<script setup lang="ts">
import { computed, onMounted, onBeforeUnmount, ref, watch } from "vue";
import Icon from "./Icon.vue";
import { request as apiRequest, ApiError } from "../api/client.mjs";
import {
  createProcessingClient,
  type ProcessingTask,
} from "../api/processing.mjs";
const props = defineProps<{
  token: string;
  kb: string;
  sources: { source_id: string; filename: string }[];
  canWrite: boolean;
  admin: boolean;
}>();
const emit = defineEmits<{ busy: [value: boolean]; admitted: [] }>();
type Version = {
  version_id: string;
  name: string;
  sources: { source_id: string; filename: string; job_id: string | null }[];
  check: { passed?: boolean; samples?: { question: string; hit: boolean }[] };
  review_note: string;
  reviewer_id: string | null;
};
type Feedback = {
  feedback_id: string;
  rating: string;
  comment: string;
  snapshot: { question: string; answer: string };
  resolution: string;
  regression: { question?: string; source_id?: string };
};
const versions = ref<Version[]>([]),
  current = ref<string | null>(null),
  feedback = ref<Feedback[]>([]),
  releases = ref<{ previous: string | null; target: string; actor: string }[]>(
    [],
  );
const previews = ref<
  Record<
    string,
    {
      preview_hash: string;
      sources: {
        filename: string;
        chunk_count: number;
        warnings: string[];
        chunks: { text: string }[];
      }[];
    }
  >
>({});
const chosen = ref<string[]>([]),
  name = ref(""),
  question = ref(""),
  expectedSource = ref(""),
  reviewNote = ref(""),
  busy = ref(false),
  error = ref(""),
  notice = ref("");
const samples = ref<{ question: string; source_id: string }[]>([]);
const caseId = ref(""),
  solutionTitle = ref(""),
  solutionText = ref(""),
  solutionNote = ref("");
const resolutions = ref<Record<string, string>>({});
const selectedId = ref("");
const selectedVersion = computed(() =>
  versions.value.find((version) => version.version_id === selectedId.value),
);
const createForm = ref<HTMLDetailsElement>();
watch(
  () => selectedVersion.value?.version_id,
  () => {
    reviewNote.value = "";
  },
);
const abort = new AbortController();
let alive = true;
let polling: ReturnType<typeof setInterval> | undefined;
const processingJobs = ref<ProcessingTask[]>([]);
const previewJobs = ref<Record<string, string>>({});
const processingClient = createProcessingClient(request);
const base = () => `/api/knowledge-bases/${props.kb}`;
async function request(
  path: string,
  method = "GET",
  body?: unknown,
  headers?: HeadersInit,
) {
  try {
    return await apiRequest(path.startsWith("/api/") ? path : base() + path, {
      method,
      headers,
      token: props.token,
      json: body,
      signal: abort.signal,
      isCurrent: () => alive,
    });
  } catch (error) {
    if (error instanceof ApiError) {
      if ([401, 403, 404].includes(error.status)) {
        versions.value = [];
        feedback.value = [];
        releases.value = [];
        previews.value = {};
      }
      error.message = error.code + "：" + error.message;
    }
    throw error;
  }
}
async function refresh() {
  const data = await request("/versions");
  if (!alive) return;
  versions.value = data.versions;
  if (
    !versions.value.some((version) => version.version_id === selectedId.value)
  ) {
    selectedId.value = versions.value[0]?.version_id || "";
  }
  current.value = data.current;
  releases.value = data.releases;
  if (props.admin) feedback.value = (await request("/feedback")).feedback;
  processingJobs.value = await processingClient.list(props.kb);
  for (const job of processingJobs.value) {
    if (
      job.kind === "preview" &&
      job.version_id &&
      job.status === "completed" &&
      (!previewJobs.value[job.version_id] ||
        (previewJobs.value[job.version_id] === job.job_id &&
          !previews.value[job.version_id]))
    ) {
      previewJobs.value[job.version_id] = job.job_id;
      previews.value[job.version_id] = await processingClient.result(
        props.kb,
        job.job_id,
      );
    }
  }
}
async function run(fn: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  emit("busy", true);
  error.value = "";
  notice.value = "";
  try {
    await fn();
  } catch (e) {
    if (alive) error.value = e instanceof Error ? e.message : "操作失败";
  } finally {
    busy.value = false;
    emit("busy", false);
  }
}
function addSample() {
  if (
    question.value.trim() &&
    expectedSource.value &&
    samples.value.length < 25
  ) {
    samples.value.push({
      question: question.value.trim(),
      source_id: expectedSource.value,
    });
    question.value = "";
  }
}
async function create() {
  await run(async () => {
    const version = await request("/versions", "POST", {
      name: name.value,
      source_ids: chosen.value,
      samples: samples.value,
    });
    selectedId.value = version.version_id;
    name.value = "";
    samples.value = [];
    await refresh();
    if (createForm.value) createForm.value.open = false;
    notice.value = "已冻结原件清单，请构建，再检查和审阅。";
  });
}
async function action(v: Version, operation: string) {
  await run(async () => {
    if (["preview", "build", "check"].includes(operation)) {
      const path = `/api/v2/knowledge-bases/${props.kb}/versions/${v.version_id}/${operation}-jobs`;
      const job = await processingClient.submit(
        path,
        operation === "build"
          ? { preview_job_id: previewJobs.value[v.version_id] }
          : undefined,
      );
      if (operation === "preview") {
        previewJobs.value[v.version_id] = job.job_id;
        delete previews.value[v.version_id];
      }
      await refresh();
      notice.value = "任务已持久保存，等待Worker处理。可刷新查看进度。";
      return;
    }
    await request(
      `/versions/${v.version_id}/${operation}`,
      "POST",
      operation === "review"
        ? { note: reviewNote.value }
        : { expected_current: current.value },
    );
    await refresh();
    notice.value =
      operation === "publish"
        ? "发布指针已更新，请新建会话使用此版本。"
        : "人工审阅记录已保存。";
  });
}
async function retryProcessing(job: ProcessingTask) {
  await run(async () => {
    await processingClient.retry(props.kb, job.job_id);
    await refresh();
  });
}
async function resolve(item: Feedback) {
  await run(async () => {
    await request(`/feedback/${item.feedback_id}/review`, "POST", {
      note: resolutions.value[item.feedback_id] || "",
      ...(question.value.trim() && expectedSource.value
        ? {
            sample: {
              question: question.value.trim(),
              source_id: expectedSource.value,
            },
          }
        : {}),
    });
    await refresh();
  });
}
function useRegression(item: Feedback) {
  question.value = item.regression.question || item.snapshot.question;
  expectedSource.value = item.regression.source_id || "";
  if (createForm.value) createForm.value.open = true;
  notice.value = "已将问题填入回归样本编辑区，请选择期望来源并添加到新版本。";
}
async function admit() {
  let saved = false;
  await run(async () => {
    await request(`/handoffs/${caseId.value}/admit`, "POST", {
      title: solutionTitle.value,
      content: solutionText.value,
      note: solutionNote.value,
    });
    saved = true;
    notice.value = "审核内容已保存为原件。请加入下一版本构建、检查与发布。";
  });
  if (saved) emit("admitted");
}
onMounted(() => {
  void run(refresh);
  polling = setInterval(() => {
    if (
      !busy.value &&
      processingJobs.value.some((job) =>
        ["queued", "running"].includes(job.status),
      )
    )
      void run(refresh);
  }, 5000);
});
onBeforeUnmount(() => {
  alive = false;
  abort.abort();
  clearInterval(polling);
  processingClient.clear();
  emit("busy", false);
});
</script>
<template>
  <section class="business-page version-workspace" aria-label="知识版本与质量">
    <div class="work-heading page-actions">
      <div class="published-summary">
        <span class="status-dot"></span><span>在线版本</span
        ><strong>{{
          versions.find((version) => version.version_id === current)?.name ||
          (current ? current.slice(0, 8) : "初始资料索引")
        }}</strong>
      </div>
      <button class="secondary-button" :disabled="busy" @click="run(refresh)">
        <Icon name="refresh" />刷新版本状态
      </button>
    </div>
    <p v-if="error" role="alert" class="work-notice is-error">{{ error }}</p>
    <p v-if="notice" role="status" class="work-notice">{{ notice }}</p>
    <details v-if="canWrite" ref="createForm" class="work-card version-create">
      <summary><Icon name="plus" />创建新版本与回归样本</summary>
      <form @submit.prevent="create">
        <div class="work-form-grid">
          <label
            >版本名称<input
              v-model="name"
              required
              maxlength="120"
              :disabled="busy"
              placeholder="为本次发布命名"
          /></label>
          <fieldset class="source-checklist">
            <legend>本版原件清单</legend>
            <label v-for="source in sources" :key="source.source_id"
              ><input
                v-model="chosen"
                type="checkbox"
                :value="source.source_id"
                :disabled="busy"
              />{{ source.filename }}</label
            >
            <p v-if="!sources.length">请先在资料与构建中上传原件。</p>
          </fieldset>
        </div>
        <div class="sample-editor">
          <h3>检索回归样本</h3>
          <div class="work-form-grid">
            <label
              >回归问题<input
                v-model="question"
                maxlength="1000"
                :disabled="busy"
                placeholder="填写本版需要验证的问题" /></label
            ><label
              >期望命中的原件<select v-model="expectedSource" :disabled="busy">
                <option value="">请选择</option>
                <option
                  v-for="source in sources"
                  :key="source.source_id"
                  :value="source.source_id"
                >
                  {{ source.filename }}
                </option>
              </select></label
            >
          </div>
          <button
            type="button"
            class="secondary-button"
            :disabled="busy || !question.trim() || !expectedSource"
            @click="addSample"
          >
            <Icon name="plus" />添加样本
          </button>
          <ol class="sample-list">
            <li v-for="(sample, index) in samples" :key="index">
              <span>{{ sample.question }}</span
              ><button
                type="button"
                class="text-button"
                :disabled="busy"
                @click="samples.splice(index, 1)"
              >
                移除
              </button>
            </li>
          </ol>
          <p class="work-hint">
            至少1题，最多25题。来源命中后仍需核对回答质量与资料适用性。
          </p>
        </div>
        <div class="work-form-footer">
          <span
            >已选 {{ chosen.length }} 份原件 · {{ samples.length }} 个样本</span
          ><button
            class="primary-button"
            :disabled="busy || !chosen.length || !samples.length"
          >
            冻结清单并创建
          </button>
        </div>
      </form>
    </details>
    <div class="version-layout">
      <aside class="work-card version-directory" aria-label="版本目录">
        <header class="work-heading">
          <h2>知识版本</h2>
          <span class="work-count">{{ versions.length }}</span>
        </header>
        <div class="version-list">
          <button
            v-for="version in versions"
            :key="version.version_id"
            :disabled="busy"
            :aria-pressed="selectedVersion?.version_id === version.version_id"
            @click="selectedId = version.version_id"
          >
            <div class="work-heading">
              <Icon name="layers" /><span
                class="work-status"
                :class="
                  current === version.version_id ? 'is-success' : 'is-neutral'
                "
                >{{ current === version.version_id ? "在线" : "保留" }}</span
              >
            </div>
            <strong>{{ version.name }}</strong
            ><small
              >{{ version.sources.length }} 份原件 ·
              {{ version.check.passed ? "检查通过" : "待检查" }}</small
            ><small>{{ version.reviewer_id ? "已审阅" : "待审阅" }}</small>
          </button>
        </div>
        <div v-if="!versions.length" class="work-empty">
          <Icon name="layers" />
          <p>创建首个版本，开始构建与检查。</p>
        </div>
      </aside>
      <div class="version-detail-column">
        <article
          v-for="version in selectedVersion ? [selectedVersion] : []"
          :key="version.version_id"
          class="work-card version-detail"
        >
          <header class="work-heading">
            <div>
              <h2>{{ version.name }}</h2>
              <p>{{ version.version_id }}</p>
            </div>
            <span
              class="work-status"
              :class="
                current === version.version_id ? 'is-success' : 'is-neutral'
              "
              >{{
                current === version.version_id ? "在线版本" : "保留版本"
              }}</span
            >
          </header>
          <div class="version-gates">
            <div>
              <span>原件</span><strong>{{ version.sources.length }} 份</strong>
            </div>
            <div>
              <span>检索检查</span
              ><strong :class="{ 'is-success-text': version.check.passed }">{{
                version.check.passed ? "通过" : "未执行 / 未通过"
              }}</strong>
            </div>
            <div>
              <span>审阅记录</span
              ><strong>{{ version.reviewer_id || "待审阅" }}</strong>
            </div>
          </div>
          <section class="detail-section">
            <div class="work-heading">
              <h3>原件与索引</h3>
              <button
                v-if="canWrite"
                class="text-button"
                :disabled="busy"
                @click="action(version, 'preview')"
              >
                预览本版切分<Icon name="chevron" />
              </button>
            </div>
            <div
              class="version-source"
              v-for="source in version.sources"
              :key="source.source_id"
            >
              <Icon name="file" /><strong>{{ source.filename }}</strong
              ><span class="work-hint">{{
                source.job_id ? "已提交构建任务" : "待构建"
              }}</span>
            </div>
            <details
              v-if="previews[version.version_id]"
              class="work-disclosure"
            >
              <summary>本版切分预览（最多20块）</summary>
              <div
                v-for="source in previews[version.version_id]?.sources"
                :key="source.filename"
              >
                <h4>{{ source.filename }} · {{ source.chunk_count }}块</h4>
                <p v-for="warning in source.warnings" :key="warning">
                  {{ warning }}
                </p>
                <pre v-for="(chunk, index) in source.chunks" :key="index">{{
                  chunk.text
                }}</pre>
              </div>
            </details>
            <div v-if="canWrite" class="work-actions">
              <button
                class="secondary-button"
                :disabled="busy || !previews[version.version_id]"
                @click="action(version, 'build')"
              >
                确认构建 / 重试</button
              ><button
                class="secondary-button"
                :disabled="busy || !!version.review_note"
                @click="action(version, 'check')"
              >
                运行检索检查
              </button>
            </div>
          </section>
          <section v-if="version.check.samples" class="detail-section">
            <h3>样本结果</h3>
            <div
              class="check-sample"
              v-for="sample in version.check.samples"
              :key="sample.question"
            >
              <span
                class="work-status"
                :class="sample.hit ? 'is-success' : 'is-error'"
                >{{ sample.hit ? "命中" : "未命中" }}</span
              >
              <p>{{ sample.question }}</p>
            </div>
          </section>
          <section
            v-if="
              processingJobs.some(
                (job) => job.version_id === version.version_id,
              )
            "
            class="detail-section"
            aria-label="版本处理任务"
          >
            <h3>处理记录</h3>
            <div class="work-table-scroll">
              <table class="work-table">
                <thead>
                  <tr>
                    <th>任务</th>
                    <th>状态</th>
                    <th>阶段</th>
                    <th>操作</th>
                  </tr>
                </thead>
                <tbody>
                  <tr
                    v-for="job in processingJobs.filter(
                      (item) => item.version_id === version.version_id,
                    )"
                    :key="job.job_id"
                  >
                    <td>
                      {{
                        {
                          preview: "切分预览",
                          build: "索引构建",
                          check: "检索检查",
                        }[job.kind] || job.kind
                      }}
                    </td>
                    <td>
                      <span
                        class="work-status"
                        :class="
                          job.status === 'completed'
                            ? 'is-success'
                            : job.status === 'failed'
                              ? 'is-error'
                              : 'is-neutral'
                        "
                        >{{
                          {
                            queued: "排队中",
                            running: "处理中",
                            completed: "已完成",
                            failed: "失败",
                            expired: "已过期",
                          }[job.status] || job.status
                        }}</span
                      >
                    </td>
                    <td>{{ job.last_error || job.stage }}</td>
                    <td>
                      <button
                        v-if="canWrite && job.can_retry"
                        class="text-button"
                        :disabled="busy"
                        @click="retryProcessing(job)"
                      >
                        重试任务</button
                      ><span v-else>—</span>
                    </td>
                  </tr>
                </tbody>
              </table>
            </div>
          </section>
          <section class="detail-section version-review">
            <h3>审阅与发布</h3>
            <p v-if="version.review_note" class="review-record">
              {{ version.review_note }}
            </p>
            <p v-else class="work-hint">
              检查通过后核对样本、原文和适用条件，再记录审阅结论。
            </p>
            <template v-if="admin"
              ><label
                >人工审阅说明（检查通过后填写）<textarea
                  v-model="reviewNote"
                  maxlength="2000"
                  :disabled="busy"
                  placeholder="说明核对的样本、原文和适用条件"
                ></textarea>
              </label>
              <div class="work-actions">
                <button
                  class="secondary-button"
                  :disabled="
                    busy || !version.check.passed || !reviewNote.trim()
                  "
                  @click="action(version, 'review')"
                >
                  确认人工审阅</button
                ><button
                  class="primary-button"
                  :disabled="
                    busy ||
                    !version.check.passed ||
                    !version.review_note ||
                    current === version.version_id
                  "
                  @click="action(version, 'publish')"
                >
                  发布 / 回退到此版本
                </button>
              </div></template
            >
            <p class="work-hint">
              发布后新会话使用此版本，已有会话继续使用原版本。
            </p>
          </section>
        </article>
        <div v-if="!selectedVersion" class="work-card work-empty version-empty">
          <Icon name="layers" />
          <h3>还没有版本</h3>
          <p>选择本版原件与回归样本，冻结后预览并构建索引。</p>
        </div>
      </div>
    </div>
    <details v-if="releases.length" class="work-card">
      <summary>
        最近发布记录<span class="work-count">{{ releases.length }}</span>
      </summary>
      <div
        class="release-record"
        v-for="(release, index) in releases"
        :key="index"
      >
        <Icon name="history" /><span>{{
          versions.find((version) => version.version_id === release.previous)
            ?.name ||
          release.previous?.slice(0, 8) ||
          "初始索引"
        }}</span
        ><Icon name="arrow" /><strong>{{
          versions.find((version) => version.version_id === release.target)
            ?.name || release.target.slice(0, 8)
        }}</strong
        ><small>{{ release.actor }}</small>
      </div>
    </details>
    <template v-if="admin">
      <details class="work-card">
        <summary>
          回答反馈与失败题<span class="work-count">{{ feedback.length }}</span>
        </summary>
        <div v-if="!feedback.length" class="work-empty">
          暂无成员主动提交的反馈。
        </div>
        <article
          v-for="item in feedback"
          :key="item.feedback_id"
          class="feedback-entry"
        >
          <span class="work-status is-neutral">{{
            { helpful: "有帮助", incorrect: "内容有误", missing: "资料缺失" }[
              item.rating
            ] || item.rating
          }}</span>
          <h3>{{ item.snapshot.question }}</h3>
          <p>{{ item.snapshot.answer }}</p>
          <blockquote>{{ item.comment }}</blockquote>
          <p v-if="item.resolution" class="review-record">
            处理结论 · {{ item.resolution }}
          </p>
          <label
            >处理说明<input
              v-model="resolutions[item.feedback_id]"
              :disabled="busy"
              maxlength="2000"
          /></label>
          <p class="work-hint">
            填写创建表单中的回归问题与期望原件，可随处理说明登记为失败回归题。
          </p>
          <div class="work-actions">
            <button
              class="secondary-button"
              :disabled="busy || !resolutions[item.feedback_id]?.trim()"
              @click="resolve(item)"
            >
              保存处理与回归题</button
            ><button
              class="text-button"
              :disabled="busy"
              @click="useRegression(item)"
            >
              填入回归样本编辑区
            </button>
          </div>
        </article>
      </details>
      <details class="work-card">
        <summary>审核人工结论入库</summary>
        <p>提交已核验的可复用内容，保存后加入新版本构建和发布。</p>
        <form @submit.prevent="admit">
          <div class="work-form-grid">
            <label
              >已结案事项ID<input
                v-model="caseId"
                pattern="[a-f0-9]{32}"
                required
                :disabled="busy" /></label
            ><label
              >知识标题<input
                v-model="solutionTitle"
                maxlength="100"
                required
                :disabled="busy"
            /></label>
          </div>
          <label
            >审核后的知识内容<textarea
              v-model="solutionText"
              maxlength="8000"
              required
              :disabled="busy"
            ></textarea></label
          ><label
            >审核依据<input
              v-model="solutionNote"
              maxlength="2000"
              required
              :disabled="busy"
          /></label>
          <div class="work-actions">
            <button class="primary-button" :disabled="busy">
              保存审核原件
            </button>
          </div>
        </form>
      </details>
    </template>
  </section>
</template>
