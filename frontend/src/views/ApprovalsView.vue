<template>
  <main class="approvals-page">
    <header class="flex-between flex-wrap">
      <div>
        <h1>审批中心</h1>
        <p class="muted small">处理工作流人工审批节点，以及零号员工/专家触发的高风险工具调用审批。</p>
      </div>
      <button class="btn" type="button" :disabled="loading" @click="load">刷新</button>
    </header>

    <div v-if="isAdmin && reviewingCount" class="panel review-jump">
      <div>
        <strong>能力包审核在「能力管理」</strong>
        <p class="muted small">当前有 {{ reviewingCount }} 个能力等待审核。这里只处理工作流停在人工审批节点的执行。</p>
      </div>
      <router-link class="btn btn-primary" to="/admin/caps">去能力管理</router-link>
    </div>

    <div v-if="error" class="error mt-12">{{ error }}</div>

    <div v-if="loading" class="muted mt-16">加载中…</div>

    <h2 class="section-title">工具调用审批</h2>
    <div v-if="!loading && !toolItems.length" class="muted small">暂无待审批的工具调用。</div>
    <div v-for="it in toolItems" :key="it.id" class="panel approval-item">
      <div class="flex-between flex-wrap">
        <div>
          <h3 style="margin: 0">{{ it.agent_name }} 请求调用 {{ it.tool_name }}</h3>
          <div class="muted small">{{ formatDate(it.created_at) }} · 会话 {{ it.conversation_id }}</div>
        </div>
      </div>
      <pre class="approval-desc">{{ JSON.stringify(it.arguments || {}, null, 2) }}</pre>
      <div class="flex mt-12" style="gap: 8px; align-items: center">
        <input v-model="toolComments[it.id]" class="input" placeholder="审批意见（可选）" />
        <button class="btn btn-success" type="button" :disabled="toolBusy[it.id]" @click="decideTool(it, true)">
          通过
        </button>
        <button class="btn btn-danger" type="button" :disabled="toolBusy[it.id]" @click="decideTool(it, false)">
          拒绝
        </button>
      </div>
    </div>

    <h2 class="section-title">工作流审批</h2>
    <div v-if="!loading && !items.length" class="muted small">工作流暂无待审批。</div>

    <div v-for="it in items" :key="it.execution_id + it.node_id" class="panel approval-item">
      <div class="flex-between flex-wrap">
        <div>
          <h3 style="margin: 0">{{ it.title || '待审批' }}</h3>
          <div class="muted small">
            {{ it.workflow_name }} · 节点 {{ it.node_id }}
            <template v-if="it.assignee"> · 指派 {{ it.assignee }}</template>
            · {{ formatDate(it.created_at) }}
          </div>
        </div>
      </div>
      <pre v-if="it.description" class="approval-desc">{{ it.description }}</pre>
      <div class="flex mt-12" style="gap: 8px; align-items: center">
        <input v-model="comments[it.execution_id + it.node_id]" class="input" placeholder="审批意见（可选）" />
        <button
          class="btn btn-success"
          type="button"
          :disabled="busy[it.execution_id + it.node_id]"
          @click="decide(it, true)"
        >通过</button>
        <button
          class="btn btn-danger"
          type="button"
          :disabled="busy[it.execution_id + it.node_id]"
          @click="decide(it, false)"
        >驳回</button>
      </div>
    </div>
  </main>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'

import { api, ApiError } from '../api'
import { adminState } from '../stores/admin'
import { authState } from '../stores/auth'
import { formatDate } from '../utils/format'

const isAdmin = computed(() => authState.user?.role === 'admin')
const reviewingCount = computed(() => adminState.reviewingCount)
const items = ref([])
const loading = ref(false)
const error = ref('')
const comments = reactive({})
const busy = reactive({})

const toolItems = ref([])
const toolComments = reactive({})
const toolBusy = reactive({})

function key(it) {
  return it.execution_id + it.node_id
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const [workflows, tools] = await Promise.all([
      api.get('/runtime/workflows/approvals'),
      api.get('/runtime/approvals')
    ])
    items.value = workflows || []
    toolItems.value = tools || []
  } catch (err) {
    error.value = err instanceof ApiError && err.status === 403
      ? '无权查看待审批项。'
      : err?.message || '加载失败'
  } finally {
    loading.value = false
  }
}

async function decideTool(it, approved) {
  toolBusy[it.id] = true
  error.value = ''
  try {
    await api.post(`/runtime/approvals/${it.id}/decide`, {
      approved,
      comment: toolComments[it.id] || ''
    })
    delete toolComments[it.id]
    await load()
  } catch (err) {
    error.value = err?.message || '操作失败'
  } finally {
    toolBusy[it.id] = false
  }
}

async function decide(it, approved) {
  const k = key(it)
  busy[k] = true
  error.value = ''
  try {
    await api.post(`/runtime/workflows/executions/${it.execution_id}/approve`, {
      node_id: it.node_id,
      approved,
      comment: comments[k] || ''
    })
    delete comments[k]
    await load()
  } catch (err) {
    error.value = err?.message || '操作失败'
  } finally {
    busy[k] = false
  }
}

onMounted(load)
</script>

<style scoped>
.approvals-page { max-width: 860px; margin: 0 auto; padding: 24px 20px 40px; }
.approvals-page h1 { margin: 0 0 4px; font-size: 22px; }
.section-title { margin: 20px 0 4px; font-size: 15px; }
.small { font-size: 12px; }
.review-jump {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 16px;
  margin-top: 16px;
  flex-wrap: wrap;
}
.review-jump p { margin: 4px 0 0; }
.approval-item { margin-top: 14px; }
.approval-desc {
  margin: 10px 0 0;
  padding: 10px 12px;
  background: var(--panel-2, #f5f7fb);
  border-radius: 8px;
  font-size: 13px;
  white-space: pre-wrap;
  word-break: break-word;
  font-family: inherit;
}
</style>
