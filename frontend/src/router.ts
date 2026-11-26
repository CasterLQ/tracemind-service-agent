import { createRouter, createWebHistory } from 'vue-router';
import KnowledgeChatPage from './components/KnowledgeChatPage.vue';
import KnowledgeSourcesPage from './components/KnowledgeSourcesPage.vue';
import KnowledgeMembersPage from './components/KnowledgeMembersPage.vue';
import KnowledgeVersionsPage from './components/KnowledgeVersionsPage.vue';
import KnowledgeHandoffsPage from './components/KnowledgeHandoffsPage.vue';
import SupportPanel from './components/SupportPanel.vue';
import HistoryPage from './components/HistoryPage.vue';
import NotFoundPage from './components/NotFoundPage.vue';

declare module 'vue-router' {
  interface RouteMeta {
    title?: string;
    group?: string;
    icon?: string;
    knowledge?: boolean;
    admin?: boolean;
    handler?: boolean;
    secondary?: boolean;
    notFound?: boolean;
  }
}

export const workspaceRoutes = [
  { path: '/chat', component: KnowledgeChatPage, meta: { title: '智能问答', icon: 'message', knowledge: true } },
  { path: '/knowledge/sources', component: KnowledgeSourcesPage, meta: { title: '资料与构建', group: '知识管理', icon: 'folder', knowledge: true } },
  { path: '/knowledge/versions', component: KnowledgeVersionsPage, meta: { title: '版本与质量', group: '知识管理', icon: 'layers', knowledge: true } },
  { path: '/service/handoffs', component: KnowledgeHandoffsPage, meta: { title: '人工服务', icon: 'headset', knowledge: true, handler: true } },
  { path: '/support', component: SupportPanel, meta: { title: '工单助手', icon: 'ticket' } },
  { path: '/settings/members', component: KnowledgeMembersPage, meta: { title: '成员与权限', icon: 'users', knowledge: true, admin: true } },
  { path: '/history', component: HistoryPage, meta: { title: '历史个人问答', icon: 'history', secondary: true } },
];

export const router = createRouter({
  history: createWebHistory(),
  routes: [
    { path: '/', redirect: to => ({ path: '/chat', query: to.query }) },
    ...workspaceRoutes,
    { path: '/:pathMatch(.*)*', component: NotFoundPage, meta: { title: '页面不存在', notFound: true } },
  ],
});
