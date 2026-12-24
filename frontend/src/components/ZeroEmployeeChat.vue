<template>
  <div class="ze-chat">
    <div v-if="error" class="alert alert-error">{{ error }}</div>
    <div class="chat-body">
      <aside class="conv-list">
        <div class="conv-list-head">
          <span>会话</span>
          <button class="btn btn-sm" type="button" :disabled="sending" @click="newConversation">新会话</button>
        </div>
        <button
          v-for="c in conversations"
          :key="c.id"
          type="button"
          class="conv-item"
          :class="{ active: c.id === conversationId }"
          @click="openConversation(c.id)"
        >
          <span class="conv-name">{{ c.title || '新会话' }}</span>
          <span class="muted conv-time">{{ formatDate(c.updated_at) }}</span>
        </button>
        <p v-if="!conversations.length" class="muted small empty-conv">暂无会话</p>
      </aside>

      <section class="chat-main">
        <div v-if="showDebug" class="debug-bar">
          <span v-if="loopPhase" class="badge">阶段：{{ loopPhase }}</span>
          <span v-if="contextStats.max_tokens" class="badge">
            上下文 {{ contextStats.estimated_tokens || 0 }} / {{ contextStats.max_tokens }}
          </span>
          <span v-if="contextStats.layers && contextStats.layers.length" class="badge">
            压缩：{{ contextStats.layers.join(' → ') }}
          </span>
          <span v-if="contextInfo.llm_module" class="badge">LLM 模块：{{ contextInfo.llm_module }}</span>
          <span v-if="contextInfo.gateway_request_id" class="badge">Gateway：{{ contextInfo.gateway_request_id }}</span>
          <span v-if="activeTeamStage" class="badge">团队：{{ activeTeamStage }}</span>
          <span v-if="memoryUpdated" class="badge">记忆已更新</span>
          <button class="btn btn-sm" type="button" @click="loadContext">刷新上下文</button>
        </div>
        <div ref="scrollEl" class="messages">
          <div v-if="!messages.length && !sending" class="muted empty-hint">
            <h2>{{ title }}</h2>
            <p>{{ subtitle }}</p>
          </div>
          <div v-for="m in messages" :key="m.id" class="msg" :class="m.role">
            <div class="bubble">
              <div v-if="m.reasoning" class="reasoning">{{ m.reasoning }}</div>
              <div v-if="m.tools && m.tools.length" class="tool-traces">
                <span
                  v-for="(t, ti) in m.tools"
                  :key="ti"
                  class="tool-chip"
                  :class="{ done: t.result !== undefined }"
                  :title="t.result || '执行中…'"
                >
                  {{ t.name }}{{ t.result === undefined ? ' …' : '' }}
                </span>
              </div>
              <div v-if="m.stages && m.stages.length" class="tool-traces">
                <span v-for="(s, si) in m.stages" :key="'stage-' + si" class="tool-chip done">
                  {{ s.stage }} · {{ s.status }}
                </span>
              </div>
              <MarkdownView
                v-if="m.role === 'assistant' && m.content"
                :content="m.content"
                class="bubble-md"
              />
              <div v-else class="content" :class="{ muted: m.role === 'assistant' }">
                {{ m.content || (m.streaming ? '思考中…' : '') }}
              </div>
            </div>
          </div>

          <div v-if="approvals.length" class="approval-box">
            <div class="approval-title">需要人工审批</div>
            <div v-for="a in approvals" :key="a.id" class="approval-item">
              <div class="approval-tool">
                <strong>{{ a.tool_name }}</strong>
                <span class="muted small">{{ a.status === 'pending' ? '等待处理' : a.status }}</span>
              </div>
              <pre class="approval-args">{{ formatArgs(a.arguments) }}</pre>
              <div v-if="a.status === 'pending'" class="approval-actions">
                <button class="btn btn-sm" type="button" :disabled="decidingId === a.id" @click="decideApproval(a, false)">
                  拒绝
                </button>
                <button
                  class="btn btn-primary btn-sm"
                  type="button"
                  :disabled="decidingId === a.id"
                  @click="decideApproval(a, true)"
                >
                  允许
                </button>
              </div>
            </div>
          </div>
        </div>

        <form class="composer" @submit.prevent="send">
          <textarea
            v-model="draft"
            class="textarea"
            rows="2"
            :placeholder="sending ? `${title} 正在思考…` : '输入消息，Enter 发送（Shift+Enter 换行）'"
            @keydown.enter.exact.prevent="send"
          ></textarea>
          <button class="btn btn-primary" type="submit" :disabled="sending || !draft.trim()">
            {{ sending ? '发送中…' : '发送' }}
          </button>
        </form>
      </section>
    </div>
  </div>
</template>

<script setup>
import { nextTick, onMounted, ref } from 'vue'

import { api, ApiError } from '../api'
import { formatDate } from '../utils/format'
import MarkdownView from './MarkdownView.vue'

const props = defineProps({
  agentName: { type: String, default: 'zero-employee' },
  title: { type: String, default: '零号员工' },
  subtitle: {
    type: String,
    default: '我可以按你的身份查询工作台日程、云盘与会议，也可以回答问题、调用已授权工具。'
  },
  showDebug: { type: Boolean, default: false }
})

const conversations = ref([])
const conversationId = ref('')
const messages = ref([])
const approvals = ref([])
const draft = ref('')
const sending = ref(false)
const decidingId = ref('')
const error = ref('')
const scrollEl = ref(null)
const contextStats = ref({})
const contextInfo = ref({})
const loopPhase = ref('')
const activeTeamStage = ref('')
const memoryUpdated = ref(false)
let seq = 0

function nextId(prefix) {
  seq += 1
  return `${prefix}-${Date.now().toString(36)}-${seq}`
}

function describeError(err) {
  if (err instanceof ApiError && err.status === 503) {
    return `${props.title} 运行时暂未配置模型网关，请联系管理员配置 LLM 或个人模型密钥。`
  }
  if (err instanceof ApiError && err.status === 403) {
    return `无权使用 ${props.title}：请联系管理员开通运行权限。`
  }
  return err?.message || '请求失败'
}

function formatArgs(args) {
  try {
    return JSON.stringify(args || {}, null, 2)
  } catch {
    return String(args || '')
  }
}

async function scrollToBottom() {
  await nextTick()
  if (scrollEl.value) scrollEl.value.scrollTop = scrollEl.value.scrollHeight
}

async function loadConversations() {
  try {
    conversations.value = await api.get(`/runtime/agents/${props.agentName}/conversations`)
  } catch (err) {
    error.value = describeError(err)
  }
}

async function loadContext() {
  if (!conversationId.value) {
    contextStats.value = {}
    contextInfo.value = {}
    return
  }
  try {
    const info = await api.get(`/runtime/conversations/${conversationId.value}/context`)
    contextInfo.value = info || {}
    if (info?.context_stats && Object.keys(info.context_stats).length) {
      contextStats.value = info.context_stats
    }
    loopPhase.value = info?.loop_phase || loopPhase.value
  } catch {
    // 调试信息失败不阻断会话
  }
}

async function loadPendingApprovals(convId) {
  if (!convId) {
    approvals.value = []
    return
  }
  try {
    const rows = await api.get('/runtime/approvals')
    approvals.value = (rows || []).filter((a) => a.conversation_id === convId && a.status === 'pending')
  } catch {
    // 审批列表失败不阻断会话查看
  }
}

function newConversation() {
  conversationId.value = ''
  messages.value = []
  approvals.value = []
  draft.value = ''
  error.value = ''
  contextStats.value = {}
  contextInfo.value = {}
  loopPhase.value = ''
  activeTeamStage.value = ''
  memoryUpdated.value = false
}

async function openConversation(id) {
  conversationId.value = id
  error.value = ''
  approvals.value = []
  try {
    const detail = await api.get(`/runtime/conversations/${id}/messages`)
    messages.value = (detail.messages || [])
      .filter((m) => m.role === 'user' || m.role === 'assistant')
      .map((m) => ({
        id: m.id,
        role: m.role,
        content: m.content || '',
        reasoning: '',
        tools: [],
        stages: [],
        streaming: false
      }))
    await loadPendingApprovals(id)
    await loadContext()
    await scrollToBottom()
  } catch (err) {
    error.value = describeError(err)
  }
}

function ensureAssistantMessage() {
  let last = messages.value[messages.value.length - 1]
  if (!last || last.role !== 'assistant' || !last.streaming) {
    last = { id: nextId('a'), role: 'assistant', content: '', reasoning: '', tools: [], stages: [], streaming: true }
    messages.value.push(last)
    // 取响应式代理，保证流式增量触发视图更新
    last = messages.value[messages.value.length - 1]
  }
  return last
}

async function finishAssistantMessage(content) {
  const last = messages.value[messages.value.length - 1]
  if (!last || last.role !== 'assistant') return
  if (content !== undefined) last.content = content
  last.streaming = false
}

function applyStreamEvent(event, assistant) {
  const type = event?.type
  if (type === 'token') {
    assistant.content += event.content || ''
  } else if (type === 'reasoning') {
    assistant.reasoning += event.content || ''
  } else if (type === 'tool_start') {
    assistant.tools.push({ name: event.name || 'tool', result: undefined })
  } else if (type === 'tool_result') {
    const name = event.name || 'tool'
    const hit = [...assistant.tools].reverse().find((t) => t.name === name && t.result === undefined)
    if (hit) hit.result = String(event.result ?? '').slice(0, 2000)
  } else if (type === 'context_stats') {
    contextStats.value = event.stats || {}
  } else if (type === 'loop_phase') {
    loopPhase.value = event.phase === 'adjust'
      ? `adjust（${event.goal_met ? '已达标' : '继续调整'}）`
      : (event.phase || '')
  } else if (type === 'team_stage') {
    const stage = { stage: event.stage || '', status: event.status || '' }
    if (stage.stage) assistant.stages = [...(assistant.stages || []), stage]
    activeTeamStage.value = event.status === 'done' ? '' : `${event.stage || ''} · ${event.status || ''}`
  } else if (type === 'memory_updated' || type === 'reflection') {
    memoryUpdated.value = true
  } else if (type === 'error') {
    error.value = event.error || '运行失败'
    assistant.streaming = false
  } else if (type === 'done') {
    return event.result || {}
  }
  return null
}

async function send() {
  const message = draft.value.trim()
  if (!message || sending.value) return
  sending.value = true
  error.value = ''
  approvals.value = []
  draft.value = ''
  try {
    if (!conversationId.value) {
      const created = await api.post(`/runtime/agents/${props.agentName}/conversations`, {
        title: '',
        channel: 'web',
        context: { source: 'market-web' }
      })
      conversationId.value = created.id
    }
    messages.value.push({ id: nextId('u'), role: 'user', content: message, reasoning: '', tools: [], stages: [], streaming: false })
    await scrollToBottom()
    const assistant = ensureAssistantMessage()
    await api.streamPost(
      `/runtime/conversations/${conversationId.value}/messages?stream=true`,
      { message },
      async (event) => {
        const result = applyStreamEvent(event, assistant)
        if (result) {
          if (result.status === 'waiting_approval') {
            approvals.value = (result.approvals || []).filter((a) => a.status === 'pending')
            if (!assistant.content.trim()) assistant.content = '该操作需要人工审批，请确认后继续。'
          } else if (typeof result.output === 'string' && result.output.trim()) {
            assistant.content = result.output
          }
          assistant.streaming = false
        }
        await scrollToBottom()
      }
    )
  } catch (err) {
    error.value = describeError(err)
    const last = messages.value[messages.value.length - 1]
    if (last && last.role === 'assistant') {
      last.streaming = false
      if (!last.content.trim()) last.content = '（请求失败）'
    }
  } finally {
    sending.value = false
    const last = messages.value[messages.value.length - 1]
    if (last && last.role === 'assistant') last.streaming = false
    await loadConversations()
    await loadPendingApprovals(conversationId.value)
    await loadContext()
    await scrollToBottom()
  }
}

async function decideApproval(approval, approved) {
  if (decidingId.value) return
  decidingId.value = approval.id
  error.value = ''
  try {
    const res = await api.post(`/runtime/approvals/${approval.id}/decide`, {
      approved,
      comment: ''
    })
    const row = approvals.value.find((a) => a.id === approval.id)
    if (row) row.status = res.approval?.status || (approved ? 'approved' : 'rejected')
    const run = res.run
    if (run && run.status === 'waiting_approval' && run.approvals?.length) {
      approvals.value = run.approvals.filter((a) => a.status === 'pending')
      return
    }
    if (run && typeof run.output === 'string' && run.output.trim()) {
      const last = [...messages.value].reverse().find((m) => m.role === 'assistant')
      if (last) last.content = run.output
      else messages.value.push({ id: nextId('a'), role: 'assistant', content: run.output, reasoning: '', tools: [], streaming: false })
    }
    if (res.pending_count > 0) {
      await loadPendingApprovals(conversationId.value)
    } else {
      approvals.value = []
    }
    await scrollToBottom()
  } catch (err) {
    error.value = describeError(err)
  } finally {
    decidingId.value = ''
  }
}

onMounted(async () => {
  await loadConversations()
  if (conversations.value.length) {
    await openConversation(conversations.value[0].id)
  }
})
</script>

<style scoped>
.small { font-size: 12px; }
.chat-body { display: grid; grid-template-columns: 230px 1fr; gap: 14px; margin-top: 12px; min-height: 58vh; }
.conv-list { border: 1px solid var(--border); border-radius: 12px; padding: 8px; background: var(--panel, #fff); height: fit-content; max-height: 68vh; overflow-y: auto; }
.conv-list-head { display: flex; justify-content: space-between; align-items: center; font-size: 12px; color: var(--muted); padding: 4px 6px; }
.conv-item { display: flex; flex-direction: column; align-items: flex-start; width: 100%; padding: 8px; border: 0; background: transparent; border-radius: 8px; cursor: pointer; text-align: left; color: inherit; }
.conv-item:hover { background: var(--hover, #f3f4f6); }
.conv-item.active { background: var(--primary-soft, #eef2ff); }
.conv-name { font-size: 13px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; max-width: 100%; }
.conv-time { font-size: 11px; }
.empty-conv { padding: 8px; }
.chat-main { display: flex; flex-direction: column; border: 1px solid var(--border); border-radius: 12px; overflow: hidden; background: var(--panel, #fff); }
.debug-bar { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; padding: 8px 12px; border-bottom: 1px solid var(--border); background: var(--hover, #f9fafb); font-size: 12px; }
.debug-bar .badge { font-size: 11px; }
.debug-bar .btn { margin-left: auto; }
.messages { flex: 1; overflow-y: auto; padding: 16px; display: flex; flex-direction: column; gap: 10px; min-height: 340px; max-height: 60vh; }
.empty-hint { margin: auto; text-align: center; max-width: 420px; }
.empty-hint h2 { margin: 0 0 8px; font-size: 20px; }
.msg { display: flex; }
.msg.user { justify-content: flex-end; }
.msg.assistant { justify-content: flex-start; }
.bubble { max-width: 82%; min-width: 0; padding: 10px 14px; border-radius: 12px; word-break: break-word; font-size: 14px; line-height: 1.65; }
.msg.user .bubble { background: var(--primary); color: #fff; border-bottom-right-radius: 4px; }
.msg.assistant .bubble { background: var(--hover, #f3f4f6); border-bottom-left-radius: 4px; }
.bubble .content { white-space: pre-wrap; }
.bubble-md { font-size: 14px; line-height: 1.65; }
.reasoning { font-size: 12px; color: var(--muted); white-space: pre-wrap; margin-bottom: 6px; opacity: 0.85; }
.tool-traces { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 6px; }
.tool-chip { font-size: 11px; padding: 2px 8px; border-radius: 999px; border: 1px solid var(--border); color: var(--muted); }
.tool-chip.done { color: var(--primary); border-color: var(--primary); }
.approval-box { border: 1px solid var(--warning, #f59e0b); border-radius: 10px; padding: 10px 12px; background: #fffbeb; }
.approval-title { font-size: 12px; font-weight: 600; color: #b45309; margin-bottom: 8px; }
.approval-item + .approval-item { margin-top: 10px; padding-top: 10px; border-top: 1px dashed var(--border); }
.approval-tool { display: flex; justify-content: space-between; gap: 10px; font-size: 13px; }
.approval-args { margin: 6px 0; padding: 8px; border-radius: 6px; background: #fff; font-size: 12px; max-height: 120px; overflow: auto; white-space: pre-wrap; }
.approval-actions { display: flex; justify-content: flex-end; gap: 8px; }
.composer { display: flex; gap: 10px; padding: 12px; border-top: 1px solid var(--border); align-items: flex-end; }
.composer .textarea { flex: 1; min-height: 44px; }
@media (max-width: 760px) {
  .chat-body { grid-template-columns: 1fr; }
  .conv-list { max-height: 180px; }
}
</style>
