import { createRouter, createWebHistory } from 'vue-router'

import LoginView from '../views/LoginView.vue'
import BrowseView from '../views/BrowseView.vue'
import CapabilityDetailView from '../views/CapabilityDetailView.vue'
import WorkflowEditorView from '../views/WorkflowEditorView.vue'
import WorkflowChatView from '../views/WorkflowChatView.vue'
import ZeroEmployeeView from '../views/ZeroEmployeeView.vue'
import AgentWizardView from '../views/AgentWizardView.vue'
import AgentEditView from '../views/AgentEditView.vue'
import AgentChatView from '../views/AgentChatView.vue'
import ApprovalsView from '../views/ApprovalsView.vue'
import MyCapabilitiesView from '../views/MyCapabilitiesView.vue'
import MySecretsView from '../views/MySecretsView.vue'
import ProfileView from '../views/ProfileView.vue'
import AdminView from '../views/AdminView.vue'
import NotFoundView from '../views/NotFoundView.vue'
import { authState, clearAuth, isTokenExpired } from '../stores/auth'

const ADMIN_TITLES = {
  caps: '能力管理',
  users: '用户管理',
  gateway: 'MCP 网关',
  llm: 'LLM 模块',
  memory: '记忆提案',
  tokens: '服务令牌',
  tools: '工具策略与审计'
}

function adminLanding(to) {
  const raw = String(to.query.tab || '')
  const query = { ...to.query }
  delete query.tab
  if (raw === 'debug') query.trial = '1'
  if (raw === 'listed') query.ctab = 'listed'
  const sectionMap = { users: 'users', gateway: 'gateway', tokens: 'tokens', tools: 'tools', roles: 'users' }
  const section = sectionMap[raw] || 'caps'
  return { path: `/admin/${section}`, query }
}

const router = createRouter({
  history: createWebHistory(import.meta.env.BASE_URL),
  routes: [
    { path: '/', component: BrowseView, meta: { title: '能力平台' } },
    { path: '/workflows/new', component: WorkflowEditorView, meta: { title: '新建能力编排', auth: true, full: true } },
    { path: '/workflows/:id/edit', component: WorkflowEditorView, props: true, meta: { title: '能力编排', auth: true, full: true } },
    { path: '/workflows/:id/chat', component: WorkflowChatView, props: true, meta: { title: '会话调试', auth: true } },
    { path: '/assistant', component: ZeroEmployeeView, meta: { title: '零号员工', auth: true } },
    { path: '/agents/new', component: AgentWizardView, meta: { title: '创建 Agent', auth: true, full: true } },
    { path: '/agents/:name/edit', component: AgentEditView, props: true, meta: { title: '编辑 Agent', auth: true, full: true } },
    { path: '/agents/:name/chat', component: AgentChatView, props: true, meta: { title: 'Agent 会话调试', auth: true } },
    { path: '/approvals', component: ApprovalsView, meta: { title: '审批中心', auth: true } },
    { path: '/login', component: LoginView, meta: { title: '登录', blank: true } },
    { path: '/capabilities/:id', component: CapabilityDetailView, props: true, meta: { title: '能力详情' } },
    { path: '/my', component: MyCapabilitiesView, meta: { title: '我的能力', auth: true } },
    { path: '/my/secrets', component: MySecretsView, meta: { title: '全局共享密钥', auth: true } },
    { path: '/profile', component: ProfileView, meta: { title: '个人中心', auth: true } },
    { path: '/admin', redirect: adminLanding, meta: { title: '治理后台', auth: true, admin: true } },
    {
      path: '/admin/:section',
      component: AdminView,
      meta: { title: '治理后台', auth: true, admin: true }
    },
    { path: '/:pathMatch(.*)*', component: NotFoundView, meta: { title: '找不到页面' } }
  ]
})

router.beforeEach((to) => {
  if (authState.token && isTokenExpired()) {
    clearAuth()
    if (to.path !== '/login') {
      return { path: '/login', query: { redirect: to.fullPath } }
    }
  }
  // SSO 回调会带 sso_token 落到 /login，即使本地还有旧会话也要先吃掉新 token
  if (to.path === '/login' && typeof to.query.sso_token === 'string' && to.query.sso_token) {
    return true
  }
  if (authState.token && to.path === '/login') {
    return typeof to.query.redirect === 'string' ? to.query.redirect : '/'
  }
  if (to.meta.auth && !authState.token) {
    return { path: '/login', query: { redirect: to.fullPath } }
  }
  if (to.meta.admin && authState.user && authState.user.role !== 'admin') {
    return '/'
  }
  const title = to.path.startsWith('/admin')
    ? ADMIN_TITLES[to.params.section] || '治理后台'
    : to.meta.title || '能力平台'
  document.title = `${title} · 企业AI能力平台`
})

export default router
