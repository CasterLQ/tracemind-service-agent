import { computed, inject, onBeforeUnmount, onMounted, ref, watch } from 'vue';
import type { InjectionKey, Ref } from 'vue';
import { request as apiRequest, ApiError } from './api/client.mjs';
import type { ChatRequest } from './api/generated';
import type { Result } from './types';
import { createProcessingClient, type ProcessingTask } from './api/processing.mjs';
type Library = {
    knowledge_base_id: string;
    name: string;
    description: string;
    role: 'admin' | 'editor' | 'reader';
    owner_id: string;
    recipe: {
        chunk_strategy: string;
        chunk_size: number;
        chunk_overlap: number;
    };
};
type Source = {
    source_id: string;
    filename: string;
    bytes: number;
    sha256?: string;
    profile?: { knowledge_model?: string | null; knowledge_version?: string | null; source_type?: string };
    job_id?: string;
    job?: {
        status: string;
        document_id?: string;
        last_error?: string;
        can_retry: boolean;
    };
};
type Preview = {
    preview_hash: string;
    pages: number;
    characters: number;
    chunk_count: number;
    warnings: string[];
    preview_truncated: boolean;
    chunks: {
        text: string;
        page_number?: number;
        chunk_index: number;
        section_path: string[];
    }[];
};
type Answer = {
    retrieval?: Result['retrieval'];
    answer: string;
    thread_id: string;
    turn_id: string;
    outcome?: string;
    decision?: {
        message: string;
        category: string;
        handoff_recommended: boolean;
    };
    citations: {
        chunk_id: string;
        filename: string;
        snippet: string;
    }[];
};
type Message = {
    message_id: string;
    role: string;
    content: string;
    turn_id: string;
    sequence: number;
};
export function useKnowledgeWorkbench(authToken: Ref<string>, onUnauthorized: () => void) {
    const token = computed(() => authToken.value);
    const ready = ref(false);
    const libraries = ref<Library[]>([]), selected = ref('');
    const active = computed(() => libraries.value.find(item => item.knowledge_base_id === selected.value));
    const canWrite = computed(() => active.value?.role === 'admin' || active.value?.role === 'editor');
    const sources = ref<Source[]>([]), members = ref<{
        user_id: string;
        role: string;
        can_handle: boolean;
    }[]>([]);
    const capability = ref({ can_handle: false, user_id: '' }), humanBusy = ref(false), control = ref('ai');
    const readyCount = computed(() => sources.value.filter(s => s.job?.status === 'completed').length);
    const blocked = computed(() => busy.value || humanBusy.value);
    const roleLabel: Record<string, string> = { reader: '阅读者', editor: '编辑者', admin: '管理员' };
    const controlLabel: Record<string, string> = { ai: 'AI处理', waiting: '等待人工', human: '人工处理中', closed: '已结案', unavailable: '权限待确认' };
    const busy = ref(false), error = ref(''), notice = ref(''), asyncEnabled = ref(false);
    const name = ref(''), description = ref(''), strategy = ref('structure'), chunkSize = ref(1000), overlap = ref(150);
    const memberId = ref(''), memberRole = ref('reader');
    const preview = ref<Preview | null>(null), previewSource = ref('');
    const previewJob = ref('');
    const processingJobs = ref<ProcessingTask[]>([]);
    const processingClient = createProcessingClient((path, method, body, headers) => request(path, method, body, false, headers));
    const question = ref(''), mode = ref<NonNullable<ChatRequest['retrieval_mode']>>('dense'), answer = ref<Answer | null>(null), thread = ref('');
    const threads = ref<{
        thread_id: string;
        updated_at: string;
    }[]>([]), messages = ref<Message[]>([]);
    const sourceText = ref('');
    const auditRows = ref<{
        actor: string;
        action: string;
        created_at: string;
        details: Record<string, unknown>;
    }[]>([]);
    async function loadAudit() {
        await run(async () => {
            auditRows.value = (await request(base() + '/audit')).audit;
        });
    }
    const feedbackComment = ref('');
    async function submitFeedback(rating: string) {
        if (!answer.value)
            return;
        await run(async () => {
            await request(base() + '/feedback', 'POST', { thread_id: answer.value!.thread_id, turn_id: answer.value!.turn_id, rating, comment: feedbackComment.value });
            notice.value = '反馈已提交给本库管理员，将共享本题与回答摘要。';
            feedbackComment.value = '';
        });
    }
    const createDetails = ref<HTMLDetailsElement>();
    const pending = ref<{
        key: string;
        body: ChatRequest;
    } | null>(null);
    let abort = new AbortController();
    let alive = true;
    let generation = 0;
    let polling: ReturnType<typeof setInterval> | undefined;
    const sourceModel = ref(''), sourceVersion = ref('');
    const queryModel = ref(''), queryVersion = ref('');
    const queryScopeInvalid = computed(() => !!queryModel.value.trim() !== !!queryVersion.value.trim());
    const sourceScopeInvalid = computed(() => !!sourceModel.value.trim() !== !!sourceVersion.value.trim());
    const base = () => '/api/knowledge-bases/' + selected.value;
    function clearContent() {
        processingClient.clear();
        processingJobs.value = [];
        previewJob.value = "";
        sourceModel.value = '';
        sourceVersion.value = '';
        queryModel.value = '';
        queryVersion.value = '';
        auditRows.value = [];
        sources.value = [];
        members.value = [];
        preview.value = null;
        previewSource.value = '';
        answer.value = null;
        thread.value = '';
        messages.value = [];
        threads.value = [];
        sourceText.value = '';
        pending.value = null;
        question.value = '';
        feedbackComment.value = '';
        memberId.value = '';
        capability.value = { can_handle: false, user_id: '' };
        control.value = 'ai';
    }
    function invalidateLibrary(message = '当前知识库权限已变化，请重新选择。') {
        generation++;
        abort.abort();
        abort = new AbortController();
        clearContent();
        selected.value = '';
        busy.value = false;
        humanBusy.value = false;
        error.value = message;
    }
    function humanWorking(value: boolean) {
        humanBusy.value = value;
    }
    function changedControl(value: string) {
        if (value === 'unavailable') {
            invalidateLibrary();
            error.value = '访问权限已变化，请重新选择有权访问的知识库。';
        }
        control.value = value;
        if (value !== 'ai') {
            pending.value = null;
            answer.value = null;
        }
    }
    async function request(path: string, method = 'GET', body?: unknown, raw = false, headers?: HeadersInit) {
        const epoch = generation;
        const form = body instanceof FormData;
        try {
            return await apiRequest(path, { method, headers, token: token.value, signal: abort.signal,
                isCurrent: () => alive && epoch === generation, onUnauthorized, body: form ? body : undefined, json: form ? undefined : body,
                responseType: raw ? 'blob' : 'json' });
        }
        catch (error) {
            if (!alive || epoch !== generation)
                throw error;
            if (error instanceof ApiError) {
                if ([401, 403, 404].includes(error.status))
                    invalidateLibrary(error.code + '：' + error.message);
                if (error.code === 'HUMAN_CONTROL') {
                    pending.value = null;
                    control.value = 'waiting';
                }
                error.message = error.code + '：' + error.message;
            }
            throw error;
        }
    }
    async function run(action: () => Promise<void>) {
        if (blocked.value || !token.value)
            return;
        const epoch = generation;
        busy.value = true;
        error.value = '';
        notice.value = '';
        try {
            await action();
        }
        catch (reason) {
            if (alive && epoch === generation)
                error.value = reason instanceof Error ? reason.message : '操作失败';
        }
        finally {
            if (epoch === generation)
                busy.value = false;
        }
    }
    async function refreshLibraries() {
        libraries.value = (await request('/api/knowledge-bases')).knowledge_bases;
        if (selected.value && !libraries.value.some(item => item.knowledge_base_id === selected.value)) {
            invalidateLibrary();
        }
    }
    async function refreshSources() {
        const data = await request(base() + '/sources');
        sources.value = data.sources;
        asyncEnabled.value = data.async_ingest_enabled;
        processingJobs.value = await processingClient.list(selected.value);
        if (!previewSource.value) {
            const latest = processingJobs.value.find(job => job.kind === 'preview' && job.source_id && job.status === 'completed');
            if (latest) {
                previewSource.value = latest.source_id!;
                previewJob.value = latest.job_id;
            }
        }
        const completed = processingJobs.value.find(job => job.job_id === previewJob.value && job.status === 'completed');
        if (completed && !preview.value)
            preview.value = await processingClient.result(selected.value, completed.job_id);
    }
    async function refreshThreads() {
        threads.value = (await request(base() + '/conversations')).conversations;
    }
    async function refreshMembers() {
        members.value = active.value?.role === 'admin' ? (await request(base() + '/members')).members : [];
    }
    async function refreshCapability() {
        capability.value = await request(base() + '/service-access');
    }
    async function grantHandler(user: string, enabled: boolean) {
        await run(async () => {
            await request(base() + `/members/${encodeURIComponent(user)}/service-access`, 'PUT', { enabled });
            await refreshMembers();
            await refreshCapability();
        });
    }
    async function selectLibrary(id: string): Promise<boolean> {
        if (id === selected.value)
            return true;
        if (blocked.value)
            return false;
        generation++;
        abort.abort();
        abort = new AbortController();
        clearContent();
        selected.value = '';
        if (!id)
            return true;
        if (!libraries.value.some(item => item.knowledge_base_id === id)) {
            error.value = '当前知识库无法访问，请重新选择。';
            return true;
        }
        selected.value = id;
        await run(async () => {
            await refreshSources();
            await refreshThreads();
            await refreshMembers();
            await refreshCapability();
        });
        return true;
    }
    async function createLibrary() {
        await run(async () => {
            const created = await request('/api/knowledge-bases', 'POST', { name: name.value, description: description.value, recipe: { chunk_strategy: strategy.value, chunk_size: chunkSize.value, chunk_overlap: overlap.value } });
            clearContent();
            selected.value = created.knowledge_base_id;
            name.value = '';
            description.value = '';
            if (createDetails.value)
                createDetails.value.open = false;
            await refreshLibraries();
            await refreshSources();
            await refreshMembers();
            await refreshCapability();
        });
    }
    async function upload(event: Event) {
        const input = event.target as HTMLInputElement;
        const files = Array.from(input.files || []);
        input.value = '';
        return uploadFiles(files);
    }
    async function uploadFiles(files: File[]): Promise<boolean> {
        if (sourceScopeInvalid.value) {
            error.value = '资料型号与版本须成对填写。';
            return false;
        }
        if (!files.length || blocked.value) return false;
        let completed = false;
        await run(async () => {
            for (const file of files) {
                const form = new FormData();
                form.append('file', file);
                if (sourceModel.value.trim() && sourceVersion.value.trim()) {
                    form.append('knowledge_model', sourceModel.value.trim());
                    form.append('knowledge_version', sourceVersion.value.trim());
                }
                await request(base() + '/sources', 'POST', form);
            }
            await refreshSources();
            notice.value = '原文件已保存，请预览后构建。';
            completed = true;
        });
        return completed;
    }
    async function viewPreview(source: Source) {
        if (previewSource.value === source.source_id && preview.value) return;
        await run(async () => {
            preview.value = null;
            previewSource.value = source.source_id;
            previewJob.value = '';
            const job = processingJobs.value
                .filter(item => item.source_id === source.source_id && item.kind === 'preview')
                .sort((a, b) => b.created_at.localeCompare(a.created_at))[0];
            if (job) {
                previewJob.value = job.job_id;
                if (job.status === 'completed') preview.value = await processingClient.result(selected.value, job.job_id);
            }
        });
    }
    async function inspect(source: Source) {
        await run(async () => {
            preview.value = null;
            previewSource.value = source.source_id;
            if (canWrite.value) {
                const job = await processingClient.submit(`/api/v2/knowledge-bases/${selected.value}/sources/${source.source_id}/preview-jobs`);
                previewJob.value = job.job_id;
                notice.value = '预览任务已保存，等待Worker处理。';
            }
            else {
                const job = processingJobs.value.find(item => item.source_id === source.source_id && item.kind === 'preview' && item.status === 'completed');
                if (!job)
                    throw new Error('当前没有完成的预览，请联系本库编辑者。');
                previewJob.value = job.job_id;
            }
            await refreshSources();
        });
    }
    async function build() {
        if (!preview.value || !previewJob.value)
            return;
        await run(async () => {
            await processingClient.submit(`/api/v2/knowledge-bases/${selected.value}/sources/${previewSource.value}/build-jobs`, { preview_job_id: previewJob.value });
            await refreshSources();
            notice.value = '构建任务已保存，等待Worker处理。';
        });
    }
    async function retryProcessing(job: ProcessingTask) {
        await run(async () => {
            await processingClient.retry(selected.value, job.job_id);
            await refreshSources();
        });
    }
    async function download(source: Source) {
        await run(async () => {
            const blob = await request(base() + `/sources/${source.source_id}/original`, 'GET', undefined, true);
            const url = URL.createObjectURL(blob);
            const a = document.createElement('a');
            a.href = url;
            a.download = source.filename;
            a.click();
            setTimeout(() => URL.revokeObjectURL(url), 1000);
        });
    }
    async function removeSource(source: Source) {
        if (!window.confirm('删除此原文件及索引？已有回答的引用将失效。'))
            return;
        await run(async () => {
            if (source.job?.document_id)
                await request(base() + '/documents/' + source.job.document_id, 'DELETE');
            await request(base() + '/sources/' + source.source_id, 'DELETE');
            preview.value = null;
            sourceText.value = '';
            answer.value = null;
            await refreshSources();
        });
    }
    async function setMember() {
        await run(async () => {
            await request(base() + '/members', 'PUT', { user_id: memberId.value, role: memberRole.value });
            memberId.value = '';
            await refreshMembers();
        });
    }
    async function revoke(user: string) {
        if (!window.confirm('撤销该用户对此知识库的访问权限？'))
            return;
        await run(async () => {
            await request(base() + '/members/' + encodeURIComponent(user), 'DELETE');
            await refreshMembers();
        });
    }
    async function removeLibrary() {
        if (!window.confirm('归档此空知识库？'))
            return;
        await run(async () => {
            await request(base(), 'DELETE');
            selected.value = '';
            clearContent();
            await refreshLibraries();
        });
    }
    async function ask() {
        if (control.value !== 'ai' || (!pending.value && queryScopeInvalid.value))
            return;
        await run(async () => {
            if (!thread.value)
                thread.value = (await request(base() + '/conversations', 'POST')).thread_id;
            if (!pending.value)
                pending.value = { key: crypto.randomUUID().replaceAll('-', ''), body: { message: question.value, retrieval_mode: mode.value, thread_id: thread.value, ...(queryModel.value.trim() && queryVersion.value.trim() ? { knowledge_model: queryModel.value.trim(), knowledge_version: queryVersion.value.trim() } : {}) } };
            const saved = pending.value!;
            const result = await request(base() + '/chat', 'POST', saved.body, false, { 'Idempotency-Key': saved.key });
            if (control.value === 'ai')
                answer.value = result;
            thread.value = result.thread_id;
            pending.value = null;
            question.value = '';
            sourceText.value = '';
            await refreshThreads();
            await loadMessages(thread.value);
        });
    }
    async function loadMessages(id: string) {
        const collected: Message[] = [];
        let after = 0;
        do {
            const page = await request(base() + `/conversations/${id}/messages?after=${after}`);
            collected.push(...page.messages);
            after = page.next_cursor || 0;
        } while (after && collected.length < 500);
        thread.value = id;
        messages.value = collected;
    }
    async function restore(id: string) {
        await run(async () => {
            answer.value = null;
            sourceText.value = '';
            control.value = (await request(base() + `/conversations/${id}/handoff`)).control_mode;
            await loadMessages(id);
        });
    }
    async function newThread() {
        if (pending.value && !window.confirm('保留的请求可能已执行。确定清除恢复信息并新建会话？'))
            return;
        await run(async () => {
            const created = await request(base() + '/conversations', 'POST');
            pending.value = null;
            thread.value = created.thread_id;
            control.value = 'ai';
            messages.value = [];
            answer.value = null;
            sourceText.value = '';
            await refreshThreads();
        });
    }
    async function citation(chunk: string) {
        if (!answer.value)
            return;
        await run(async () => {
            const data = await request(base() + `/conversations/${answer.value!.thread_id}/turns/${answer.value!.turn_id}/citations/${chunk}`);
            sourceText.value = data.text;
        });
    }
    const statuses: Record<string, string> = { queued: '排队中', running: '构建中', completed: '构建完成', failed: '构建失败', expired: '任务过期，请重新预览构建' };
    watch(authToken, async (value) => {
        generation++;
        const epoch = generation;
        abort.abort();
        abort = new AbortController();
        clearContent();
        libraries.value = [];
        selected.value = '';
        name.value = '';
        description.value = '';
        strategy.value = 'structure';
        chunkSize.value = 1000;
        overlap.value = 150;
        memberRole.value = 'reader';
        mode.value = 'dense';
        busy.value = false;
        humanBusy.value = false;
        ready.value = false;
        error.value = '';
        notice.value = '';
        if (value) {
            await run(refreshLibraries);
            if (epoch === generation)
                ready.value = true;
        }
    }, { immediate: true });
    onMounted(() => {
        polling = setInterval(() => {
            if (token.value && !blocked.value && selected.value && processingJobs.value.some(item => ['queued', 'running'].includes(item.status)))
                void run(refreshSources);
        }, 5000);
    });
    onBeforeUnmount(() => {
        alive = false;
        generation++;
        abort.abort();
        clearInterval(polling);
        clearContent();
    });
    return {
        token, ready, libraries, selected, active, canWrite,
        sources, members, capability, humanBusy, control, readyCount,
        blocked, roleLabel, controlLabel, busy, error, notice,
        asyncEnabled, name, description, strategy, chunkSize, overlap,
        memberId, memberRole, preview, previewSource, previewJob, processingJobs,
        question, mode, answer, thread, threads, messages,
        sourceText, auditRows, feedbackComment, createDetails, pending, sourceModel,
        sourceVersion, queryModel, queryVersion, queryScopeInvalid, sourceScopeInvalid, processingClient,
        clearContent, humanWorking, changedControl, run, refreshLibraries, refreshSources,
        refreshThreads, refreshMembers, refreshCapability, grantHandler, selectLibrary, createLibrary,
        upload, uploadFiles, viewPreview, inspect, build, retryProcessing, download, removeSource,
        setMember, revoke, removeLibrary, ask, loadMessages, restore,
        newThread, citation, statuses, loadAudit, submitFeedback
    };
}
export type KnowledgeWorkbench = ReturnType<typeof useKnowledgeWorkbench>;
export type KnowledgeContext = import('vue').UnwrapNestedRefs<KnowledgeWorkbench>;
export const knowledgeKey: InjectionKey<KnowledgeContext> = Symbol('knowledge-workspace');
export function useKnowledgeContext(): KnowledgeContext {
    const context = inject(knowledgeKey);
    if (!context)
        throw new Error('知识库工作区尚未初始化');
    return context;
}
