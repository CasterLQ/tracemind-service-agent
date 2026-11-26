<script setup lang="ts">import { computed, onBeforeUnmount, provide, reactive, ref, watch } from 'vue';
import { useRoute } from 'vue-router';
import WorkbenchLayout from './components/WorkbenchLayout.vue';
import KnowledgePanel from './components/KnowledgePanel.vue';
import Icon from './components/Icon.vue';
import { router } from './router';
import { knowledgeKey, useKnowledgeWorkbench } from './useKnowledgeWorkbench';
import { useWorkbench } from './useWorkbench';
import { request as apiRequest, ApiError } from './api/client.mjs';
import type { LoginInput } from './api/generated';
const { board, state } = useWorkbench();
const route = useRoute();
const accessToken = ref('');
const supportToken = ref('');
const authMode = ref('dev');
const username = ref('');
const password = ref('');
const authError = ref('');
const authenticating = ref(false);
const supportBusy = ref(false);
const connectDialog = ref<HTMLDialogElement>();
let authEpoch = 0;
let authAbort: AbortController | null = null;
const knowledge = reactive(useKnowledgeWorkbench(supportToken, () => board.disconnect('登录会话已失效，请重新连接。')));
provide(knowledgeKey, knowledge);
const pageProps = computed(() => {
    if (route.path === '/history')
        return { state: state.value, board };
    if (route.path === '/support')
        return { token: supportToken.value };
    return {};
});
async function openConnect() {
    accessToken.value = '';
    password.value = '';
    authError.value = '';
    try {
        authMode.value = (await apiRequest('/api/auth/config')).mode;
    }
    catch (e) {
        authError.value = e instanceof Error ? e.message : '无法读取登录配置';
    }
    connectDialog.value?.showModal();
}
function closeConnect() {
    authEpoch++;
    authAbort?.abort();
    authAbort = null;
    authenticating.value = false;
    password.value = '';
    if (state.value.connecting)
        board.disconnect();
    accessToken.value = '';
    connectDialog.value?.close();
}
async function connect() {
    if (authenticating.value)
        return;
    authenticating.value = true;
    const epoch = ++authEpoch;
    authAbort = new AbortController();
    authError.value = '';
    const previous = supportToken.value;
    let created = false;
    let token = accessToken.value;
    accessToken.value = '';
    try {
        if (authMode.value === 'session') {
            const input: LoginInput = { username: username.value, password: password.value };
            const data = await apiRequest('/api/auth/login', { signal: authAbort.signal, method: 'POST', json: input });
            password.value = '';
            token = data.access_token;
            created = true;
            if (epoch !== authEpoch)
                throw new Error('连接已取消');
        }
        if (authMode.value === 'session' && previous && previous !== token) {
            try {
                await apiRequest('/api/auth/logout', { method: 'POST', token: previous });
            }
            catch (e) {
                if (!(e instanceof ApiError && e.status === 401))
                    throw new Error('原会话撤销未确认，请先重试退出。');
            }
        }
        if (epoch !== authEpoch)
            throw new Error('连接已取消');
        if (await board.connect(token)) {
            supportToken.value = token;
            connectDialog.value?.close();
        }
        else if (authMode.value === 'session' && token)
            await apiRequest('/api/auth/logout', { method: 'POST', token });
    }
    catch (e) {
        if (created && token) {
            try {
                await apiRequest('/api/auth/logout', { method: 'POST', token });
            }
            catch { /* Expiry bounds an unconfirmed network revocation. */
            }
        }
        if (epoch === authEpoch)
            authError.value = e instanceof Error ? e.message : '连接失败';
    }
    finally {
        if (epoch === authEpoch) {
            password.value = '';
            authenticating.value = false;
            authAbort = null;
        }
    }
}
async function disconnect() {
    let message = '已退出，本页数据已清除。';
    if (authMode.value === 'session' && supportToken.value) {
        try {
            await apiRequest('/api/auth/logout', { method: 'POST', token: supportToken.value });
        }
        catch {
            message = '本地连接已清除；网络恢复前无法确认服务端撤销。';
        }
    }
    board.disconnect(message);
    closeConnect();
}
function requestedLibrary(value: unknown): string {
    return typeof value === 'string' ? value : '';
}
const removeGuard = router.beforeEach(async (to, from) => {
    if (to.fullPath === from.fullPath)
        return true;
    if (knowledge.blocked || state.value.busy || state.value.documentBusy || state.value.loadingHistory || state.value.memoryBusy || supportBusy.value)
        return false;
    if (from.path === '/history' && state.value.pending) {
        if (!window.confirm('离开将清除历史问答的本页恢复信息，服务端可能仍在处理。继续吗？'))
            return false;
        board.newThread(true);
    }
    if (from.path === '/chat' && knowledge.pending && to.path !== from.path && (!to.meta.knowledge || requestedLibrary(to.query.kb) === knowledge.selected)) {
        if (!window.confirm('当前问答结果尚未确认。原请求保留在本次连接中，可返回智能问答继续重试。现在离开吗？'))
            return false;
    }
    if (state.value.connected && knowledge.ready && to.meta.knowledge) {
        const id = requestedLibrary(to.query.kb);
        if (id !== knowledge.selected && knowledge.pending && !window.confirm('切换知识库会清除本页原请求恢复信息。服务端可能仍在处理，继续吗？'))
            return false;
    }
    return true;
});
watch([() => route.fullPath, () => knowledge.ready, supportToken], async () => {
    if (!supportToken.value || !knowledge.ready || !route.meta.knowledge)
        return;
    const id = requestedLibrary(route.query.kb);
    if (id !== knowledge.selected)
        await knowledge.selectLibrary(id);
});
watch(() => state.value.connected, connected => {
    if (!connected) {
        supportToken.value = '';
        supportBusy.value = false;
    }
});
onBeforeUnmount(() => {
    removeGuard();
    authAbort?.abort();
});
</script>

<template>
  <WorkbenchLayout :connected="state.connected" :health="state.health" :connecting="state.connecting || authenticating" @connect="openConnect" @disconnect="disconnect">
    <div v-if="state.error || state.notice" class="workspace-notification" :class="{ error: !!state.error }" role="status"><div><strong v-if="state.error">{{ state.error.code }}</strong><span>{{ state.error?.message || state.notice }}</span><code v-if="state.error?.trace_id">{{ state.error.trace_id }}</code></div><button class="icon-button" aria-label="关闭提示" @click="board.clearError()"><Icon name="close" /></button></div>
    <RouterView v-slot="{ Component }">
      <KnowledgePanel v-if="state.connected && route.meta.knowledge">
        <component :is="Component" :key="route.path + ':' + knowledge.selected" />
      </KnowledgePanel>
      <component :is="Component" v-else-if="state.connected || route.meta.notFound" :key="route.path + ':' + supportToken" v-bind="pageProps" @connect="openConnect" @activity="supportBusy = $event" @unauthorized="board.disconnect('登录会话已失效，请重新连接。')" />
      <section v-else class="workspace-connect-card"><div class="connect-card-icon"><Icon :name="route.meta.icon || 'message'" /></div><h2>连接你的知识工作区</h2><p>登录后访问知识库、向资料提问，并处理需要跟进的服务事项。</p><button class="primary-button" @click="openConnect">连接工作区<Icon name="arrow" /></button></section>
    </RouterView>
  </WorkbenchLayout>
    <dialog ref="connectDialog" class="modal" @cancel.prevent="closeConnect" @close="accessToken = ''"><form @submit.prevent="connect"><div class="modal-heading"><span class="modal-symbol"><Icon name="link" /></span><button class="icon-button" type="button" aria-label="关闭连接设置" @click="closeConnect"><Icon name="close" /></button></div><span class="eyebrow">YOUR PRIVATE WORKSPACE</span><h2>{{ state.connected ? '连接设置' : '连接你的知识空间' }}</h2><p>{{authMode==='session' ? '使用管理员配置的账号登录。会话仅保留在本页内存，退出会撤销会话。' : '使用服务端开发令牌连接。令牌只保留在本页内存。'}}</p><template v-if="authMode==='session'"><label for="login-user">用户ID</label><input id="login-user" v-model="username" autocomplete="username" pattern="[a-z0-9_-]{1,128}" required :disabled="authenticating" /><label for="login-password">密码</label><input id="login-password" v-model="password" type="password" autocomplete="current-password" maxlength="256" required :disabled="authenticating" /></template><label v-else for="access-token">访问令牌</label><input v-if="authMode==='dev'" id="access-token" v-model="accessToken" type="password" autocomplete="off" placeholder="输入访问令牌" required autofocus :disabled="state.connecting" /><p v-if="authError" class="form-error" role="alert">{{authError}}</p><p v-if="state.error" class="form-error">{{ state.error.message }}</p><button class="primary-button modal-submit" :disabled="state.connecting || authenticating">{{ state.connecting || authenticating ? '正在连接…' : state.connected ? '切换连接' : '连接工作区' }}<Icon name="arrow" /></button><button v-if="state.connected" class="text-button disconnect-button" type="button" @click="disconnect">断开当前连接</button></form></dialog>

</template>
