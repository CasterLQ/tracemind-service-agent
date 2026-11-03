<script setup lang="ts">
import { onMounted, ref } from 'vue';
import { useSupport } from '../useSupport';
const props = defineProps<{token: string}>();
const {run, recent, ticket, error, busy, submit, reply, action, restore, refresh} = useSupport(props.token);
const asset = ref('A102'), message = ref('A102设备一直报E07，帮我查原因并安排处理。'), supplement = ref('');
const labels: Record<string,string> = {pending:'待执行',running:'处理中',needs_input:'需要补充',awaiting_confirmation:'等待确认',completed:'已建单',answered:'已回答',failed:'未完成',cancelled:'已取消',interrupted:'执行中断'};
onMounted(refresh);
</script>
<template>
  <section class="support-panel" aria-label="服务助手">
    <span class="eyebrow">业务办理 · Agent</span><h1>知迹服务助手</h1>
    <p>查询设备与故障资料，确认后创建工单。A102为合成演示设备，不代表真实设备接入。</p>
    <form @submit.prevent="submit(message, asset)">
      <label>设备编号<input v-model="asset" maxlength="64" placeholder="A102，可留空后补充" :disabled="busy" /></label>
      <label>需要处理的问题<textarea v-model="message" maxlength="2000" required :disabled="busy"></textarea></label>
      <button class="primary-button" :disabled="busy">{{busy ? '处理中，请稍候…' : '查询并准备处理方案'}}</button>
    </form>
    <p v-if="error" class="support-error" role="alert">{{error}}</p>
    <article v-if="run" class="support-card" aria-live="polite">
      <h2>{{labels[run.status] || run.status}}</h2><code>运行 {{run.run_id.slice(0,8)}}</code>
      <p>{{run.data.answer}}</p><p v-if="run.data.error">错误：{{run.data.error}}</p>
      <p>Chat尝试 {{run.chat_attempts}} · Embedding尝试 {{run.embedding_attempts}} · 工具 {{run.tool_calls}}</p>
      <ul v-if="run.data.citations?.length"><li v-for="cite in run.data.citations" :key="cite.chunk_id">知识来源：{{cite.filename}} · {{cite.chunk_id.slice(0,8)}}<template v-if="cite.section_path?.length"> · {{cite.section_path.join(' / ')}}</template></li></ul>
      <details v-if="run.data.observations?.length"><summary>查看业务查询与工具记录</summary><pre>{{JSON.stringify(run.data.observations, null, 2)}}</pre></details>
      <form v-if="run.status === 'needs_input'" @submit.prevent="reply(asset, supplement)"><label>补充信息<textarea v-model="supplement" maxlength="1000" :disabled="busy"></textarea></label><button class="secondary-button" :disabled="busy">提交补充信息</button></form>
      <section v-if="run.action" class="support-card">
        <h3>工单草稿 · {{run.action.payload.asset_code}}</h3><p>{{run.action.payload.model}}</p><p>{{run.action.payload.summary}}</p><p>草稿状态：{{run.action.status}} · 有效期至 {{new Date(run.action.expires_at).toLocaleString()}}</p>
        <div v-if="run.action.status === 'pending'"><button class="primary-button" :disabled="busy" @click="action(true)">确认创建工单</button> <button class="secondary-button" :disabled="busy" @click="action(false)">取消草稿</button></div>
      </section>
      <section v-if="ticket" class="support-card"><h3>数据库执行回执</h3><p>工单编号：{{ticket.ticket_id}}</p><p>当前状态：{{ticket.status}}（待处理，尚未自动派单）</p></section>
      <button class="secondary-button" :disabled="busy" @click="restore(run.run_id)">刷新当前结果</button>
    </article>
    <h2>最近业务记录 <button class="secondary-button" :disabled="busy" @click="refresh">刷新列表</button></h2>
    <ul><li v-for="item in recent" :key="item.run_id"><button class="secondary-button" :disabled="busy" @click="restore(item.run_id)">{{labels[item.status] || item.status}} · {{item.message}}</button></li></ul>
  </section>
</template>
<style scoped>
.support-panel{overflow:auto;padding:24px;max-width:960px;width:100%;margin:auto;box-sizing:border-box}.support-panel h1{font-size:28px;margin:12px 0}.support-panel p{line-height:1.7;white-space:pre-wrap}.support-panel label{display:block;margin:12px 0}.support-panel input,.support-panel textarea{display:block;width:100%;padding:12px;border:1px solid #cbd5e1;border-radius:10px;font:inherit;box-sizing:border-box;background:#fff;color:#172033}.support-panel textarea{min-height:90px}.support-card{border:1px solid #d9e1ec;background:#f8fafc;border-radius:14px;padding:18px;margin:18px 0}.support-panel pre{overflow:auto;max-height:260px;white-space:pre-wrap;word-break:break-word}.support-error{color:#b42318}.support-panel li{margin:8px 0}.support-panel button{white-space:normal;overflow-wrap:anywhere}.support-panel code{overflow-wrap:anywhere}
</style>
