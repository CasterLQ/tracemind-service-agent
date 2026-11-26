<script setup lang="ts">
import { toRefs } from "vue";
import { useKnowledgeContext } from "../useKnowledgeWorkbench";
import Icon from "./Icon.vue";

const {
  active,
  sources,
  members,
  blocked,
  roleLabel,
  memberId,
  memberRole,
  auditRows,
  grantHandler,
  setMember,
  revoke,
  removeLibrary,
  loadAudit,
} = toRefs(useKnowledgeContext());
</script>

<template>
  <section class="business-page members-workspace" aria-label="成员权限管理">
    <section class="work-card">
      <header class="work-heading">
        <div>
          <h2>成员授权</h2>
          <p>使用已配置的用户 ID 添加成员或调整资料角色。</p>
        </div>
        <Icon name="users" />
      </header>
      <form class="member-grant-form" @submit.prevent="setMember">
        <label
          >服务端已配置的用户ID<input
            v-model="memberId"
            required
            maxlength="128"
            placeholder="输入用户 ID"
            :disabled="blocked"
        /></label>
        <label
          >资料角色<select v-model="memberRole" :disabled="blocked">
            <option value="reader">阅读者 · 资料和问答</option>
            <option value="editor">编辑者 · 接入与构建</option>
            <option value="admin">管理员 · 成员管理</option>
          </select></label
        >
        <button class="primary-button" :disabled="blocked">
          <Icon name="plus" />保存角色
        </button>
      </form>
    </section>
    <section class="work-card">
      <header class="work-heading">
        <div>
          <h2>
            知识库成员<span class="work-count">{{ members.length }}</span>
          </h2>
          <p>
            人工处理权限单独授权。管理员通过成员主动交接或反馈查看问题摘要。
          </p>
        </div>
      </header>
      <div class="work-table-scroll">
        <table class="work-table member-table">
          <thead>
            <tr>
              <th>成员</th>
              <th>资料角色</th>
              <th>人工处理权限</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="member in members" :key="member.user_id">
              <td>
                <div class="member-identity">
                  <span class="member-avatar"><Icon name="user" /></span>
                  <div>
                    <strong>{{ member.user_id }}</strong
                    ><small v-if="member.user_id === active?.owner_id"
                      >知识库创建者</small
                    >
                  </div>
                </div>
              </td>
              <td>
                <span
                  class="work-status"
                  :class="member.role === 'admin' ? 'is-primary' : 'is-neutral'"
                  >{{ roleLabel[member.role] }}</span
                >
              </td>
              <td>
                <label class="permission-toggle"
                  ><input
                    type="checkbox"
                    :checked="member.can_handle"
                    :aria-label="`人工处理权限 ${member.user_id}`"
                    :disabled="blocked"
                    @change="
                      grantHandler(
                        member.user_id,
                        ($event.target as HTMLInputElement).checked,
                      )
                    "
                  /><span>{{
                    member.can_handle ? "已授权" : "未授权"
                  }}</span></label
                >
              </td>
              <td>
                <button
                  v-if="member.user_id !== active?.owner_id"
                  class="text-button danger"
                  :disabled="blocked"
                  :aria-label="`撤销成员权限 ${member.user_id}`"
                  @click="revoke(member.user_id)"
                >
                  撤销权限</button
                ><span v-else class="work-hint">创建者</span>
              </td>
            </tr>
            <tr v-if="!members.length">
              <td colspan="4">
                <div class="work-empty">暂无可展示的成员。</div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>
    <details class="work-card audit-section">
      <summary>权限与发布审计</summary>
      <div class="work-heading">
        <p>读取当前知识库最近的授权及发布操作。</p>
        <button class="secondary-button" :disabled="blocked" @click="loadAudit">
          <Icon name="refresh" />读取最近审计
        </button>
      </div>
      <div class="work-table-scroll">
        <table class="work-table">
          <thead>
            <tr>
              <th>时间</th>
              <th>操作人</th>
              <th>操作</th>
              <th>详情</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="(item, index) in auditRows" :key="index">
              <td>{{ new Date(item.created_at).toLocaleString("zh-CN") }}</td>
              <td>{{ item.actor }}</td>
              <td>
                <code>{{ item.action }}</code>
              </td>
              <td>
                <details>
                  <summary>查看详情</summary>
                  <pre>{{ JSON.stringify(item.details, null, 2) }}</pre>
                </details>
              </td>
            </tr>
            <tr v-if="!auditRows.length">
              <td colspan="4">
                <div class="work-empty">点击读取最近审计，查看操作记录。</div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </details>
    <div class="archive-library">
      <p>归档前需先清理此库的全部原件。</p>
      <button
        class="text-button danger"
        :disabled="blocked || !!sources.length"
        @click="removeLibrary"
      >
        <Icon name="trash" />归档空知识库
      </button>
    </div>
  </section>
</template>
