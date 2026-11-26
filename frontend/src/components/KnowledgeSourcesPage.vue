<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { useRouter } from "vue-router";
import { useKnowledgeContext } from "../useKnowledgeWorkbench";
import type { ProcessingTask } from "../api/processing.mjs";
import Icon from "./Icon.vue";

const kb = useKnowledgeContext();
const router = useRouter();
type Source = (typeof kb.sources)[number];
const search = ref("");
const librarySearch = ref("");
const stateFilter = ref("all");
const typeFilter = ref("all");
const page = ref(1);
const pageSize = ref(10);
const uploadDialog = ref<HTMLDialogElement>();
const createDialog = ref<HTMLDialogElement>();
const detailDialog = ref<HTMLDialogElement>();
const fileInput = ref<HTMLInputElement>();
const files = ref<File[]>([]);
const uploadError = ref("");
const dragging = ref(false);
const selectedSourceId = ref("");
const detailTab = ref<"overview" | "preview" | "tasks">("overview");
const detailSource = computed(() =>
  kb.sources.find((item) => item.source_id === selectedSourceId.value),
);
watch(detailSource, (source) => {
  if (!source) detailDialog.value?.close();
});
const sourceJobs = computed(() =>
  kb.processingJobs.filter((item) => item.source_id),
);
const detailJobs = computed(() =>
  sourceJobs.value.filter((item) => item.source_id === selectedSourceId.value),
);
const libraries = computed(() =>
  kb.libraries.filter((item) =>
    item.name.toLowerCase().includes(librarySearch.value.trim().toLowerCase()),
  ),
);
const taskLabels: Record<string, string> = {
  queued: "排队中",
  running: "处理中",
  completed: "已完成",
  failed: "失败",
  expired: "已过期",
  cancelled: "已取消",
};
const kindLabels: Record<string, string> = {
  preview: "切分预览",
  build: "索引构建",
  check: "质量检查",
};
const stateLabels: Record<string, string> = {
  unbuilt: "待构建",
  completed: "已构建",
  queued: "排队中",
  running: "构建中",
  failed: "构建失败",
  expired: "已过期",
};

function latestJob(source: Source, kind?: string): ProcessingTask | undefined {
  return sourceJobs.value
    .filter(
      (item) =>
        item.source_id === source.source_id && (!kind || item.kind === kind),
    )
    .sort((a, b) => b.created_at.localeCompare(a.created_at))[0];
}
function sourceState(source: Source): string {
  return latestJob(source, "build")?.status || source.job?.status || "unbuilt";
}
function fileType(source: Source): string {
  return source.filename.split(".").pop()?.toLowerCase() || "other";
}
function fileSize(bytes: number): string {
  return bytes < 1024
    ? `${bytes} B`
    : bytes < 1024 * 1024
      ? `${(bytes / 1024).toFixed(1)} KB`
      : `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}
function date(value: string): string {
  return new Date(value).toLocaleString("zh-CN", { hour12: false });
}
const completedCount = computed(
  () => kb.sources.filter((item) => sourceState(item) === "completed").length,
);
const activeJobs = computed(() =>
  sourceJobs.value.filter((item) =>
    ["queued", "running"].includes(item.status),
  ),
);
const failedCount = computed(
  () =>
    kb.sources.filter((item) =>
      ["failed", "expired"].includes(sourceState(item)),
    ).length,
);
const filteredSources = computed(() => {
  const query = search.value.trim().toLowerCase();
  return kb.sources.filter((source) => {
    const matchesSearch = [
      source.filename,
      source.source_id,
      source.profile?.knowledge_model,
      source.profile?.knowledge_version,
    ].some((value) => value?.toLowerCase().includes(query));
    return (
      matchesSearch &&
      (stateFilter.value === "all" ||
        sourceState(source) === stateFilter.value) &&
      (typeFilter.value === "all" || fileType(source) === typeFilter.value)
    );
  });
});
const pageCount = computed(() =>
  Math.max(1, Math.ceil(filteredSources.value.length / pageSize.value)),
);
const visibleSources = computed(() =>
  filteredSources.value.slice(
    (page.value - 1) * pageSize.value,
    page.value * pageSize.value,
  ),
);
const hasFilters = computed(
  () =>
    !!search.value || stateFilter.value !== "all" || typeFilter.value !== "all",
);
const totalBytes = computed(() =>
  kb.sources.reduce((sum, source) => sum + source.bytes, 0),
);
watch([search, stateFilter, typeFilter, pageSize], () => {
  page.value = 1;
});
watch(pageCount, (count) => {
  page.value = Math.min(page.value, count);
});

function clearFilters() {
  search.value = "";
  stateFilter.value = "all";
  typeFilter.value = "all";
}
async function selectLibrary(id: string) {
  if (!kb.blocked)
    await router.push({ path: "/knowledge/sources", query: { kb: id } });
}
async function refresh() {
  await kb.run(async () => {
    await kb.refreshLibraries();
    if (kb.selected) await kb.refreshSources();
  });
}
function showUpload() {
  files.value = [];
  uploadError.value = "";
  uploadDialog.value?.showModal();
}
function addFiles(incoming: File[]) {
  uploadError.value = "";
  if (incoming.some((file) => !/\.(pdf|md|txt)$/i.test(file.name))) {
    uploadError.value = "请选择 PDF、Markdown 或 TXT 文件。";
    return;
  }
  if (incoming.some((file) => file.size > 10 * 1024 * 1024)) {
    uploadError.value = "单个文件大小须在 10 MB 以内。";
    return;
  }
  for (const file of incoming) {
    if (
      !files.value.some(
        (item) =>
          item.name === file.name &&
          item.size === file.size &&
          item.lastModified === file.lastModified,
      )
    )
      files.value.push(file);
  }
}
function chooseFiles(event: Event) {
  const input = event.target as HTMLInputElement;
  addFiles(Array.from(input.files || []));
  input.value = "";
}
function dropFiles(event: DragEvent) {
  dragging.value = false;
  if (!kb.blocked) addFiles(Array.from(event.dataTransfer?.files || []));
}
async function submitUpload() {
  if (await kb.uploadFiles(files.value)) {
    files.value = [];
    uploadDialog.value?.close();
  }
}
async function createLibrary() {
  const previous = kb.selected;
  await kb.createLibrary();
  if (kb.selected && kb.selected !== previous && !kb.error) {
    createDialog.value?.close();
    await router.push({
      path: "/knowledge/sources",
      query: { kb: kb.selected },
    });
  }
}
async function openDetails(
  source: Source,
  tab: "overview" | "preview" | "tasks" = "overview",
) {
  selectedSourceId.value = source.source_id;
  detailTab.value = tab;
  await nextTick();
  detailDialog.value?.showModal();
  if (tab === "preview") await kb.viewPreview(source);
}
async function selectDetailTab(tab: "overview" | "preview" | "tasks") {
  detailTab.value = tab;
  if (tab === "preview" && detailSource.value)
    await kb.viewPreview(detailSource.value);
}
async function inspect() {
  if (detailSource.value) await kb.inspect(detailSource.value);
}
async function removeSource(source: Source) {
  await kb.removeSource(source);
  if (!kb.sources.some((item) => item.source_id === source.source_id))
    detailDialog.value?.close();
}
function closeDialog(dialog: HTMLDialogElement | undefined) {
  if (!kb.blocked) dialog?.close();
}
</script>

<template>
  <section class="sources-page" aria-label="资料管理">
    <aside class="library-directory">
      <div class="directory-heading">
        <h2>知识库目录</h2>
        <button
          class="icon-button"
          aria-label="刷新知识库目录"
          :disabled="kb.blocked"
          @click="refresh"
        >
          <Icon name="refresh" />
        </button>
      </div>
      <p class="directory-caption">{{ kb.libraries.length }} 个可访问知识库</p>
      <div v-if="kb.libraries.length > 5" class="directory-search">
        <Icon name="search" /><input
          v-model="librarySearch"
          aria-label="搜索知识库"
          placeholder="搜索知识库"
        />
      </div>
      <div class="library-list">
        <button
          v-for="library in libraries"
          :key="library.knowledge_base_id"
          class="library-item"
          :class="{ selected: kb.selected === library.knowledge_base_id }"
          :disabled="kb.blocked"
          :aria-pressed="kb.selected === library.knowledge_base_id"
          @click="selectLibrary(library.knowledge_base_id)"
        >
          <Icon name="folder" /><span
            ><strong>{{ library.name }}</strong
            ><small>{{ kb.roleLabel[library.role] }}</small></span
          ><Icon
            v-if="kb.selected === library.knowledge_base_id"
            name="chevron"
          />
        </button>
        <p v-if="!libraries.length" class="directory-empty">
          {{
            kb.libraries.length
              ? "没有匹配的知识库"
              : "创建知识库，开始管理资料。"
          }}
        </p>
      </div>
      <button
        class="create-library-button"
        :disabled="kb.blocked || !!kb.pending"
        @click="createDialog?.showModal()"
      >
        <Icon name="plus" />创建知识库
      </button>
      <div v-if="kb.active" class="directory-recipe">
        <span>当前切分方案</span
        ><strong>{{
          kb.active.recipe.chunk_strategy === "structure"
            ? "按章节结构"
            : "固定字符"
        }}</strong>
        <p>
          {{ kb.active.recipe.chunk_size }} 字符 · 重叠
          {{ kb.active.recipe.chunk_overlap }}
        </p>
        <p>已用 {{ fileSize(totalBytes) }} / 100 MB</p>
      </div>
    </aside>

    <div class="sources-main">
      <header class="sources-heading">
        <div>
          <h2>{{ kb.active?.name || "知识库资料" }}</h2>
          <p>
            {{
              kb.active?.description ||
              "集中管理原件，预览切分并构建可检索的知识。"
            }}
          </p>
        </div>
        <div class="sources-heading-actions">
          <button
            class="secondary-button"
            :disabled="kb.blocked"
            @click="refresh"
          >
            <Icon name="refresh" />刷新</button
          ><button
            v-if="kb.canWrite"
            class="primary-button"
            :disabled="kb.blocked"
            @click="showUpload"
          >
            <Icon name="upload" />上传资料
          </button>
        </div>
      </header>

      <template v-if="kb.active">
        <div class="source-summary">
          <div>
            <span class="summary-dot all"></span><span>全部资料</span
            ><strong>{{ kb.sources.length }}</strong>
          </div>
          <div>
            <span class="summary-dot ready"></span><span>已构建</span
            ><strong>{{ completedCount }}</strong>
          </div>
          <div>
            <span class="summary-dot working"></span><span>处理中任务</span
            ><strong>{{ activeJobs.length }}</strong>
          </div>
          <div>
            <span class="summary-dot failed"></span><span>构建异常</span
            ><strong>{{ failedCount }}</strong>
          </div>
        </div>
        <div class="sources-filter-panel">
          <div class="sources-filters">
            <label class="source-search"
              ><span>搜索资料</span>
              <div>
                <Icon name="search" /><input
                  v-model="search"
                  placeholder="搜索文件名称、ID、型号或版本"
                /></div
            ></label>
            <label
              ><span>构建状态</span
              ><select v-model="stateFilter" aria-label="构建状态">
                <option value="all">全部状态</option>
                <option value="unbuilt">待构建</option>
                <option value="completed">已构建</option>
                <option value="queued">排队中</option>
                <option value="running">构建中</option>
                <option value="failed">构建失败</option>
                <option value="expired">已过期</option>
              </select></label
            >
            <label
              ><span>文件类型</span
              ><select v-model="typeFilter" aria-label="文件类型">
                <option value="all">全部类型</option>
                <option value="pdf">PDF</option>
                <option value="md">Markdown</option>
                <option value="txt">TXT</option>
              </select></label
            >
          </div>
          <div class="filter-panel-footer">
            <span>当前匹配 {{ filteredSources.length }} 份资料</span
            ><button
              class="text-button"
              :disabled="!hasFilters"
              @click="clearFilters"
            >
              清空筛选
            </button>
          </div>
        </div>
        <p v-if="!kb.asyncEnabled" class="source-service-notice">
          <Icon name="activity" />后台构建服务暂未启用，资料上传后可保留原件。
        </p>
        <div class="sources-table-scroll">
          <table class="sources-table">
            <thead>
              <tr>
                <th scope="col">资料名称</th>
                <th scope="col">构建状态</th>
                <th scope="col">适用范围</th>
                <th scope="col">最近任务</th>
                <th scope="col" class="source-actions-column">操作</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="source in visibleSources" :key="source.source_id">
                <td>
                  <div class="source-name-cell">
                    <span class="source-file-icon" :class="fileType(source)"
                      ><Icon name="file"
                    /></span>
                    <div>
                      <button
                        class="source-title"
                        :disabled="kb.blocked"
                        @click="openDetails(source)"
                      >
                        {{ source.filename }}
                      </button>
                      <div class="source-file-meta">
                        <span>{{ fileType(source).toUpperCase() }}</span
                        ><span>{{ fileSize(source.bytes) }}</span>
                      </div>
                    </div>
                  </div>
                </td>
                <td>
                  <span class="source-status" :class="sourceState(source)"
                    ><i></i
                    >{{
                      stateLabels[sourceState(source)] || sourceState(source)
                    }}</span
                  >
                </td>
                <td>
                  <div
                    v-if="source.profile?.knowledge_model"
                    class="source-scope"
                  >
                    <span>{{ source.profile.knowledge_model }}</span
                    ><small>{{ source.profile.knowledge_version }}</small>
                  </div>
                  <span v-else class="source-muted">通用资料</span>
                </td>
                <td>
                  <button
                    v-if="latestJob(source)"
                    class="source-job-link"
                    :disabled="kb.blocked"
                    @click="openDetails(source, 'tasks')"
                  >
                    <span>{{ kindLabels[latestJob(source)!.kind] }}</span
                    ><small
                      :class="{
                        'task-error': latestJob(source)!.status === 'failed',
                      }"
                      >{{
                        taskLabels[latestJob(source)!.status] ||
                        latestJob(source)!.status
                      }}</small
                    ></button
                  ><span v-else class="source-muted">暂无任务</span>
                </td>
                <td>
                  <div class="source-row-actions">
                    <button
                      class="text-button"
                      :disabled="kb.blocked"
                      @click="openDetails(source, 'preview')"
                    >
                      切分预览</button
                    ><button
                      class="text-button"
                      :disabled="kb.blocked"
                      @click="kb.download(source)"
                    >
                      下载</button
                    ><button
                      class="source-more"
                      :disabled="kb.blocked"
                      :aria-label="'查看资料详情 ' + source.filename"
                      @click="openDetails(source)"
                    >
                      <Icon name="chevron" />
                    </button>
                  </div>
                </td>
              </tr>
              <tr v-if="!visibleSources.length">
                <td colspan="5">
                  <div class="source-table-empty">
                    <span
                      ><Icon :name="hasFilters ? 'search' : 'folder'"
                    /></span>
                    <h3>
                      {{
                        hasFilters ? "没有找到匹配的资料" : "知识库中还没有资料"
                      }}
                    </h3>
                    <p>
                      {{
                        hasFilters
                          ? "调整搜索条件或清空筛选后重试。"
                          : kb.canWrite
                            ? "上传 PDF、Markdown 或 TXT，开始整理你的知识。"
                            : "编辑者上传并构建资料后，可在这里查看。"
                      }}
                    </p>
                    <button
                      v-if="hasFilters"
                      class="secondary-button"
                      @click="clearFilters"
                    >
                      清空筛选</button
                    ><button
                      v-else-if="kb.canWrite"
                      class="primary-button"
                      :disabled="kb.blocked"
                      @click="showUpload"
                    >
                      <Icon name="upload" />上传第一份资料
                    </button>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <footer class="source-table-footer">
          <span
            >共 {{ filteredSources.length }} 份资料<span
              v-if="filteredSources.length"
            >
              · 第 {{ (page - 1) * pageSize + 1 }}–{{
                Math.min(page * pageSize, filteredSources.length)
              }}
              份</span
            ></span
          >
          <div class="source-pagination">
            <select v-model.number="pageSize" aria-label="每页资料数量">
              <option :value="10">10 条 / 页</option>
              <option :value="20">20 条 / 页</option>
              <option :value="50">50 条 / 页</option></select
            ><button
              aria-label="上一页资料"
              :disabled="page <= 1"
              @click="page--"
            >
              <Icon name="chevron" /></button
            ><span>{{ page }} / {{ pageCount }}</span
            ><button
              aria-label="下一页资料"
              :disabled="page >= pageCount"
              @click="page++"
            >
              <Icon name="chevron" />
            </button>
          </div>
        </footer>
      </template>
      <div v-else class="source-table-empty source-no-library">
        <span><Icon name="folder" /></span>
        <h3>选择知识库，查看资料</h3>
        <p>从左侧选择知识库，或创建新的知识库。</p>
        <button
          class="primary-button"
          :disabled="kb.blocked"
          @click="createDialog?.showModal()"
        >
          <Icon name="plus" />创建知识库
        </button>
      </div>
    </div>

    <Teleport to="body">
      <dialog
        ref="uploadDialog"
        class="source-drawer"
        aria-labelledby="source-upload-title"
        @cancel="kb.blocked && $event.preventDefault()"
        @click="$event.target === uploadDialog && closeDialog(uploadDialog)"
      >
        <div class="source-drawer-inner">
          <header class="source-drawer-heading">
            <div>
              <h2 id="source-upload-title">上传资料</h2>
              <p>{{ kb.active?.name }}</p>
            </div>
            <button
              class="icon-button"
              aria-label="关闭上传"
              :disabled="kb.blocked"
              @click="closeDialog(uploadDialog)"
            >
              <Icon name="close" />
            </button>
          </header>
          <div class="source-drawer-body">
            <div
              class="upload-dropzone"
              :class="{ dragging }"
              @dragover.prevent="dragging = true"
              @dragleave.prevent="dragging = false"
              @drop.prevent="dropFiles"
            >
              <span class="upload-drop-icon"><Icon name="upload" /></span>
              <h3>将文件拖到这里，或点击选择</h3>
              <p>支持 PDF、Markdown、TXT，单个文件最大 10 MB</p>
              <button
                class="secondary-button"
                :disabled="kb.blocked"
                @click="fileInput?.click()"
              >
                选择文件</button
              ><input
                ref="fileInput"
                class="source-hidden-input"
                type="file"
                multiple
                accept=".pdf,.md,.txt"
                aria-label="选择上传资料"
                :disabled="kb.blocked"
                @change="chooseFiles"
              />
            </div>
            <ul v-if="files.length" class="upload-file-list">
              <li
                v-for="(file, index) in files"
                :key="file.name + ':' + file.lastModified"
              >
                <Icon name="file" /><span
                  ><strong>{{ file.name }}</strong
                  ><small>{{ fileSize(file.size) }}</small></span
                ><button
                  class="icon-button"
                  :aria-label="'移除待上传文件 ' + file.name"
                  :disabled="kb.blocked"
                  @click="files.splice(index, 1)"
                >
                  <Icon name="close" />
                </button>
              </li>
            </ul>
            <p v-if="uploadError" class="drawer-error" role="alert">
              {{ uploadError }}
            </p>
            <h3 class="drawer-section-title">适用范围</h3>
            <p class="drawer-hint">
              填写设备型号和资料版本，可在问答时精确匹配。留空归为通用资料。
            </p>
            <div class="source-form-fields">
              <label
                >设备型号<input
                  v-model="kb.sourceModel"
                  placeholder="例如 MMU"
                  maxlength="128"
                  :disabled="kb.blocked" /></label
              ><label
                >资料版本<input
                  v-model="kb.sourceVersion"
                  placeholder="与型号成对填写"
                  maxlength="64"
                  :disabled="kb.blocked"
              /></label>
            </div>
            <p v-if="kb.sourceScopeInvalid" class="drawer-error" role="alert">
              设备型号与资料版本须成对填写。
            </p>
            <p v-if="kb.error" class="drawer-error" role="alert">
              {{ kb.error }}
            </p>
            <div class="drawer-info">
              <Icon name="file" />
              <p>原文件会保留在知识库中。上传后可预览切分，再确认构建索引。</p>
            </div>
          </div>
          <footer class="source-drawer-footer">
            <span>{{
              files.length
                ? `已选择 ${files.length} 个文件`
                : "请选择需要上传的资料"
            }}</span
            ><button
              class="secondary-button"
              :disabled="kb.blocked"
              @click="closeDialog(uploadDialog)"
            >
              取消</button
            ><button
              class="primary-button"
              :disabled="kb.blocked || !files.length || kb.sourceScopeInvalid"
              @click="submitUpload"
            >
              {{ kb.busy ? "上传中…" : "确认上传" }}
            </button>
          </footer>
        </div>
      </dialog>

      <dialog
        ref="createDialog"
        class="source-create-dialog"
        aria-labelledby="source-create-title"
        @cancel="kb.blocked && $event.preventDefault()"
      >
        <form @submit.prevent="createLibrary">
          <header class="source-drawer-heading">
            <div>
              <h2 id="source-create-title">创建知识库</h2>
              <p>组织资料，为团队提供可追溯的知识。</p>
            </div>
            <button
              type="button"
              class="icon-button"
              aria-label="关闭创建知识库"
              :disabled="kb.blocked"
              @click="closeDialog(createDialog)"
            >
              <Icon name="close" />
            </button>
          </header>
          <div class="source-drawer-body">
            <div class="source-form-fields">
              <label class="source-span-all"
                >知识库名称<input
                  v-model="kb.name"
                  maxlength="120"
                  placeholder="例如 设备维护手册"
                  required
                  :disabled="kb.blocked" /></label
              ><label class="source-span-all"
                >说明<textarea
                  v-model="kb.description"
                  maxlength="2000"
                  rows="3"
                  placeholder="描述知识库的用途和资料范围"
                  :disabled="kb.blocked"
                ></textarea></label
              ><label class="source-span-all"
                >切分策略<select v-model="kb.strategy" :disabled="kb.blocked">
                  <option value="structure">按章节结构切分</option>
                  <option value="chars">固定字符切分</option>
                </select></label
              ><label
                >块大小（字符）<input
                  v-model.number="kb.chunkSize"
                  type="number"
                  min="100"
                  max="8000"
                  required
                  :disabled="kb.blocked" /></label
              ><label
                >重叠字符<input
                  v-model.number="kb.overlap"
                  type="number"
                  min="0"
                  :max="kb.chunkSize - 1"
                  required
                  :disabled="kb.blocked"
              /></label>
            </div>
            <p class="drawer-hint">
              切分配置创建后固定，适用于此知识库后续接入的资料。
            </p>
            <p v-if="kb.error" class="drawer-error" role="alert">
              {{ kb.error }}
            </p>
          </div>
          <footer class="source-drawer-footer">
            <button
              type="button"
              class="secondary-button"
              :disabled="kb.blocked"
              @click="closeDialog(createDialog)"
            >
              取消</button
            ><button
              class="primary-button"
              :disabled="kb.blocked || !!kb.pending"
            >
              {{ kb.busy ? "创建中…" : "创建知识库" }}
            </button>
          </footer>
        </form>
      </dialog>

      <dialog
        ref="detailDialog"
        class="source-drawer source-detail-drawer"
        aria-labelledby="source-detail-title"
        @cancel="kb.blocked && $event.preventDefault()"
        @click="$event.target === detailDialog && closeDialog(detailDialog)"
      >
        <div v-if="detailSource" class="source-drawer-inner">
          <header class="source-drawer-heading">
            <div>
              <span class="detail-eyebrow">资料详情</span>
              <h2 id="source-detail-title">{{ detailSource.filename }}</h2>
              <p>
                {{ fileType(detailSource).toUpperCase() }} ·
                {{ fileSize(detailSource.bytes) }} · {{ kb.active?.name }}
              </p>
            </div>
            <button
              class="icon-button"
              aria-label="关闭资料详情"
              :disabled="kb.blocked"
              @click="closeDialog(detailDialog)"
            >
              <Icon name="close" />
            </button>
          </header>
          <nav class="source-detail-tabs" aria-label="资料详情栏目">
            <button
              v-for="tab in ['overview', 'preview', 'tasks'] as const"
              :key="tab"
              :class="{ active: detailTab === tab }"
              :aria-pressed="detailTab === tab"
              :disabled="kb.blocked"
              @click="selectDetailTab(tab)"
            >
              {{
                {
                  overview: "基本信息",
                  preview: "切分预览",
                  tasks: "处理任务",
                }[tab]
              }}<span v-if="tab === 'tasks' && detailJobs.length">{{
                detailJobs.length
              }}</span>
            </button>
          </nav>
          <div class="source-drawer-body">
            <p v-if="kb.error" class="drawer-error" role="alert">
              {{ kb.error }}
            </p>
            <p v-if="kb.notice" class="drawer-info" role="status">
              {{ kb.notice }}
            </p>
            <template v-if="detailTab === 'overview'">
              <h3 class="drawer-section-title">原件信息</h3>
              <dl class="source-properties">
                <div>
                  <dt>文件名称</dt>
                  <dd>{{ detailSource.filename }}</dd>
                </div>
                <div>
                  <dt>构建状态</dt>
                  <dd>
                    <span
                      class="source-status"
                      :class="sourceState(detailSource)"
                      ><i></i
                      >{{
                        stateLabels[sourceState(detailSource)] ||
                        sourceState(detailSource)
                      }}</span
                    >
                  </dd>
                </div>
                <div>
                  <dt>文件大小</dt>
                  <dd>{{ fileSize(detailSource.bytes) }}</dd>
                </div>
                <div>
                  <dt>适用型号</dt>
                  <dd>
                    {{ detailSource.profile?.knowledge_model || "通用资料" }}
                  </dd>
                </div>
                <div>
                  <dt>资料版本</dt>
                  <dd>
                    {{ detailSource.profile?.knowledge_version || "未限定" }}
                  </dd>
                </div>
                <div>
                  <dt>资料 ID</dt>
                  <dd class="source-monospace">{{ detailSource.source_id }}</dd>
                </div>
                <div v-if="detailSource.sha256">
                  <dt>文件指纹</dt>
                  <dd class="source-monospace">{{ detailSource.sha256 }}</dd>
                </div>
              </dl>
              <h3 class="drawer-section-title">切分配置</h3>
              <div class="source-recipe-card">
                <strong>{{
                  kb.active?.recipe.chunk_strategy === "structure"
                    ? "按章节结构切分"
                    : "固定字符切分"
                }}</strong>
                <p>
                  块大小 {{ kb.active?.recipe.chunk_size }} 字符 · 重叠
                  {{ kb.active?.recipe.chunk_overlap }} 字符
                </p>
              </div>
              <p v-if="detailSource.job?.last_error" class="drawer-error">
                {{ detailSource.job.last_error }}
              </p>
            </template>
            <template v-else-if="detailTab === 'preview'">
              <div
                v-if="kb.preview && kb.previewSource === detailSource.source_id"
                class="source-preview"
              >
                <div class="preview-metrics">
                  <div>
                    <strong>{{ kb.preview.pages }}</strong
                    ><span>页</span>
                  </div>
                  <div>
                    <strong>{{ kb.preview.characters }}</strong
                    ><span>字符</span>
                  </div>
                  <div>
                    <strong>{{ kb.preview.chunk_count }}</strong
                    ><span>分块</span>
                  </div>
                </div>
                <p
                  v-for="warning in kb.preview.warnings"
                  :key="warning"
                  class="drawer-error"
                >
                  {{ warning }}
                </p>
                <p v-if="kb.preview.preview_truncated" class="drawer-hint">
                  展示前 20 个分块，构建时处理全部文本。
                </p>
                <details
                  v-for="chunk in kb.preview.chunks"
                  :key="chunk.chunk_index"
                  class="source-chunk"
                >
                  <summary>
                    分块 {{ chunk.chunk_index + 1
                    }}<span>{{
                      chunk.section_path.join(" / ") ||
                      (chunk.page_number
                        ? `第 ${chunk.page_number} 页`
                        : "正文")
                    }}</span>
                  </summary>
                  <pre>{{ chunk.text }}</pre>
                </details>
                <button
                  v-if="kb.canWrite"
                  class="primary-button preview-build-button"
                  :disabled="kb.blocked || !kb.asyncEnabled"
                  @click="kb.build"
                >
                  <Icon name="layers" />确认并构建索引
                </button>
              </div>
              <div v-else class="source-table-empty drawer-empty">
                <span><Icon name="file" /></span>
                <h3>
                  {{
                    kb.busy
                      ? "正在读取切分预览…"
                      : detailJobs.some(
                            (job) =>
                              job.kind === "preview" &&
                              ["queued", "running"].includes(job.status),
                          )
                        ? "切分预览正在处理"
                        : "还没有可用的切分预览"
                  }}
                </h3>
                <p>预览完成后可检查分块内容，再确认构建。</p>
                <button
                  v-if="kb.canWrite"
                  class="primary-button"
                  :disabled="
                    kb.blocked ||
                    !kb.asyncEnabled ||
                    detailJobs.some(
                      (job) =>
                        job.kind === 'preview' &&
                        ['queued', 'running'].includes(job.status),
                    )
                  "
                  @click="inspect"
                >
                  生成切分预览</button
                ><button
                  v-else
                  class="secondary-button"
                  :disabled="kb.blocked"
                  @click="kb.run(kb.refreshSources)"
                >
                  刷新预览状态
                </button>
              </div>
            </template>
            <template v-else>
              <div class="detail-task-heading">
                <h3 class="drawer-section-title">处理记录</h3>
                <button
                  class="text-button"
                  :disabled="kb.blocked"
                  @click="kb.run(kb.refreshSources)"
                >
                  刷新状态
                </button>
              </div>
              <div
                v-if="!detailJobs.length"
                class="source-table-empty drawer-empty"
              >
                <span><Icon name="activity" /></span>
                <h3>暂无处理任务</h3>
                <p>生成切分预览后，可以在这里跟踪任务。</p>
              </div>
              <article
                v-for="job in detailJobs"
                :key="job.job_id"
                class="detail-task-card"
              >
                <div>
                  <strong>{{ kindLabels[job.kind] || job.kind }}</strong
                  ><span class="source-status" :class="job.status"
                    ><i></i>{{ taskLabels[job.status] || job.status }}</span
                  >
                </div>
                <p>{{ date(job.created_at) }}</p>
                <p>当前阶段 {{ job.stage }}</p>
                <p v-if="job.last_error" class="drawer-error">
                  {{ job.last_error }}
                </p>
                <button
                  v-if="kb.canWrite && job.can_retry"
                  class="text-button"
                  :disabled="kb.blocked"
                  @click="kb.retryProcessing(job)"
                >
                  重试任务
                </button>
              </article>
            </template>
          </div>
          <footer class="source-drawer-footer">
            <button
              v-if="kb.canWrite"
              class="source-delete-button"
              :disabled="
                kb.blocked ||
                ['queued', 'running'].includes(sourceState(detailSource)) ||
                detailJobs.some((job) =>
                  ['queued', 'running'].includes(job.status),
                )
              "
              @click="removeSource(detailSource)"
            >
              <Icon name="trash" />删除资料及索引</button
            ><button
              class="secondary-button"
              :disabled="kb.blocked"
              @click="kb.download(detailSource)"
            >
              <Icon name="file" />下载原件
            </button>
          </footer>
        </div>
      </dialog>
    </Teleport>
  </section>
</template>

<style scoped src="../sources.css"></style>
