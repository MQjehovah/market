<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { useRouter } from 'vue-router'
import { api } from '../api'
import { TYPE_LABELS } from '../utils/format'

const props = defineProps({
  show: { type: Boolean, default: false },
  cap: { type: Object, default: null },
  title: { type: String, default: '试用' }
})
const emit = defineEmits(['close'])
const router = useRouter()

const params = reactive({})
const complexParams = reactive({})
const jsonInput = ref('{}')
const textInput = ref('')
const mode = ref('form')
const result = ref(null)
const error = ref('')
const stopped = ref(false)
const busy = ref(false)
const copied = ref(false)
/** @type {import('vue').Ref<AbortController | null>} */
const abortCtrl = ref(null)
const liveReasoning = ref('')
const liveOutput = ref('')
const liveTools = ref([])
const liveRound = ref(0)
const liveStatus = ref('')
const mcpTools = ref([])
const mcpSelected = ref('')
const mcpParams = ref('{}')
const mcpMode = ref('form')
const mcpFormParams = reactive({})
const mcpComplexParams = reactive({})
const mcpConnecting = ref(false)
const mcpConnected = ref(false)
const mcpError = ref('')

const schema = computed(() => props.cap?.input_schema || {})
const hasSchema = computed(() => Object.keys(schema.value.properties || {}).length > 0)
const isTool = computed(() => props.cap?.type === 'tool')
const isAgent = computed(() => props.cap?.type === 'agent')
const isPlugin = computed(() => props.cap?.type === 'plugin')
const isSkill = computed(() => props.cap?.type === 'skill')
const isWorkflow = computed(() => props.cap?.type === 'workflow')
const isMcp = computed(() => props.cap?.type === 'mcp')
const isAgentLike = computed(() => isAgent.value || isPlugin.value)
const pluginComponents = computed(() => {
  const s = props.cap?.input_schema || {}
  if (s.kind !== 'plugin') return []
  return Array.isArray(s.components) ? s.components : []
})
const selectedMcpTool = computed(() => mcpTools.value.find((t) => t.name === mcpSelected.value) || null)
const mcpToolSchema = computed(
  () => selectedMcpTool.value?.inputSchema || selectedMcpTool.value?.input_schema || {}
)
const mcpHasSchema = computed(() => Object.keys(mcpToolSchema.value.properties || {}).length > 0)

function defaultValue(prop) {
  if (prop.default !== undefined) return prop.default
  if (prop.type === 'boolean') return false
  if (prop.type === 'integer' || prop.type === 'number') return 0
  if (prop.type === 'array') return []
  if (prop.type === 'object') return {}
  if (Array.isArray(prop.enum) && prop.enum.length) return prop.enum[0]
  return ''
}

function schemaDefaults(schema) {
  const out = {}
  for (const [name, prop] of Object.entries(schema?.properties || {})) {
    out[name] = defaultValue(prop)
  }
  return out
}

function isComplex(prop) {
  return prop?.type === 'object' || prop?.type === 'array'
}

function resetLive() {
  liveReasoning.value = ''
  liveOutput.value = ''
  liveTools.value = []
  liveRound.value = 0
  liveStatus.value = ''
}

function statusText(ev) {
  const phase = ev?.phase || ''
  const detail = ev?.detail || ''
  if (phase === 'resolving_deps') return '准备中：解析依赖…'
  if (phase === 'connecting_mcp') return detail ? `准备中：连接 ${detail}…` : '准备中：连接 MCP…'
  if (phase === 'ready') return '准备完成，开始推理…'
  return phase ? `准备中：${phase}` : ''
}

const wfExecId = ref('')

async function stopRun() {
  const eid = wfExecId.value
  if (eid) {
    try {
      await api.post(`/runtime/workflows/executions/${eid}/cancel`, {})
    } catch {
      /* ignore */
    }
  }
  const ctrl = abortCtrl.value
  if (ctrl) {
    ctrl.abort()
    abortCtrl.value = null
  }
}

function isAbortError(e) {
  return (
    e?.name === 'AbortError' ||
    e?.code === 20 ||
    (typeof DOMException !== 'undefined' && e instanceof DOMException && e.name === 'AbortError')
  )
}

function reset() {
  stopRun()
  result.value = null
  error.value = ''
  stopped.value = false
  busy.value = false
  copied.value = false
  resetLive()
  Object.keys(params).forEach((k) => delete params[k])
  Object.keys(complexParams).forEach((k) => delete complexParams[k])
  jsonInput.value = '{}'
  textInput.value = ''
  mcpTools.value = []
  mcpSelected.value = ''
  mcpParams.value = '{}'
  mcpMode.value = 'form'
  Object.keys(mcpFormParams).forEach((k) => delete mcpFormParams[k])
  Object.keys(mcpComplexParams).forEach((k) => delete mcpComplexParams[k])
  mcpConnecting.value = false
  mcpConnected.value = false
  mcpError.value = ''
  if (isTool.value && hasSchema.value) {
    mode.value = 'form'
    for (const [name, prop] of Object.entries(schema.value.properties || {})) {
      if (isComplex(prop)) {
        complexParams[name] = JSON.stringify(defaultValue(prop), null, 2)
      } else {
        params[name] = defaultValue(prop)
      }
    }
  } else {
    mode.value = 'json'
  }
}

watch(
  () => props.show,
  (v) => {
    if (v) {
      reset()
      if (props.cap?.type === 'mcp') connectMcp()
    }
  }
)

function hydrateMcpForm(schema) {
  Object.keys(mcpFormParams).forEach((k) => delete mcpFormParams[k])
  Object.keys(mcpComplexParams).forEach((k) => delete mcpComplexParams[k])
  const propsMap = schema?.properties || {}
  mcpMode.value = Object.keys(propsMap).length ? 'form' : 'json'
  for (const [name, prop] of Object.entries(propsMap)) {
    if (isComplex(prop)) {
      mcpComplexParams[name] = JSON.stringify(defaultValue(prop), null, 2)
    } else {
      mcpFormParams[name] = defaultValue(prop)
    }
  }
}

watch(mcpSelected, (name) => {
  const tool = mcpTools.value.find((t) => t.name === name)
  const schema = tool?.inputSchema || tool?.input_schema || {}
  mcpParams.value = JSON.stringify(schemaDefaults(schema), null, 2)
  hydrateMcpForm(schema)
})

function isMcpRequired(name) {
  return (mcpToolSchema.value.required || []).includes(name)
}

function collectMcpFormParams() {
  const input = {}
  for (const [name, prop] of Object.entries(mcpToolSchema.value.properties || {})) {
    if (isComplex(prop)) {
      try {
        input[name] = JSON.parse(mcpComplexParams[name] || 'null')
      } catch {
        throw new Error(`参数 ${name} 不是合法 JSON`)
      }
    } else {
      input[name] = mcpFormParams[name]
    }
  }
  return input
}

function collectMcpParams() {
  if (mcpMode.value === 'json' || !mcpHasSchema.value) {
    return JSON.parse(mcpParams.value || '{}')
  }
  return collectMcpFormParams()
}

function switchMcpMode(m) {
  if (m === 'json' && mcpHasSchema.value) {
    try {
      mcpParams.value = JSON.stringify(collectMcpFormParams(), null, 2)
    } catch {
      mcpParams.value = JSON.stringify(schemaDefaults(mcpToolSchema.value), null, 2)
    }
  } else if (m === 'form' && mcpHasSchema.value) {
    try {
      const parsed = JSON.parse(mcpParams.value || '{}')
      for (const [name, prop] of Object.entries(mcpToolSchema.value.properties || {})) {
        const val = parsed[name] !== undefined ? parsed[name] : defaultValue(prop)
        if (isComplex(prop)) mcpComplexParams[name] = JSON.stringify(val, null, 2)
        else mcpFormParams[name] = val
      }
    } catch {
      hydrateMcpForm(mcpToolSchema.value)
    }
  }
  mcpMode.value = m
}

function isRequired(name) {
  return (schema.value.required || []).includes(name)
}

function collectToolParams() {
  const input = {}
  for (const [name, prop] of Object.entries(schema.value.properties || {})) {
    if (isComplex(prop)) {
      try {
        input[name] = JSON.parse(complexParams[name] || 'null')
      } catch {
        throw new Error(`参数 ${name} 不是合法 JSON`)
      }
    } else {
      input[name] = params[name]
    }
  }
  return input
}

function switchMode(m) {
  mode.value = m
  if (m === 'json') {
    jsonInput.value = JSON.stringify(schemaDefaults(schema.value), null, 2)
  }
}

function onAgentStreamEvent(ev) {
  if (!ev || !ev.type) return
  if (ev.type === 'status') {
    liveStatus.value = statusText(ev)
    return
  }
  if (ev.type === 'round_start') {
    liveStatus.value = ''
    liveRound.value = Number(ev.round) || liveRound.value + 1
    return
  }
  if (ev.type === 'reasoning') {
    liveReasoning.value += ev.content || ''
    return
  }
  if (ev.type === 'token') {
    liveOutput.value += ev.content || ''
    return
  }
  if (ev.type === 'tool_start') {
    liveTools.value.push({
      name: ev.name || '',
      arguments: ev.arguments || '',
      result: '',
      pending: true
    })
    return
  }
  if (ev.type === 'tool_result') {
    const name = ev.name || ''
    for (let i = liveTools.value.length - 1; i >= 0; i -= 1) {
      const row = liveTools.value[i]
      if (row.name === name && row.pending) {
        row.result = ev.result || ''
        row.pending = false
        return
      }
    }
    liveTools.value.push({
      name,
      arguments: '',
      result: ev.result || '',
      pending: false
    })
    return
  }
  if (ev.type === 'done') {
    const envelope = ev.result || {}
    // 扁平 + 信封双形态，兼容 resultState.pick 与 steps 模板
    result.value = { ok: true, action: 'agent_task', result: envelope, ...envelope }
    if (envelope.output) liveOutput.value = envelope.output
    return
  }
  if (ev.type === 'canceled') {
    stopped.value = true
    return
  }
  if (ev.type === 'error') {
    error.value = ev.error || '执行失败'
  }
}

async function run() {
  error.value = ''
  stopped.value = false
  result.value = null
  resetLive()
  const cap = props.cap
  if (!cap) return
  const ctrl = isAgentLike.value || isWorkflow.value ? new AbortController() : null
  if (ctrl) abortCtrl.value = ctrl
  busy.value = true
  try {
    const name = encodeURIComponent(cap.name)
    if (isAgentLike.value) {
      await api.streamPost(
        `/runtime/agents/${name}/tasks?stream=true`,
        { task: textInput.value },
        onAgentStreamEvent,
        { signal: ctrl.signal }
      )
      if (!result.value && !error.value && !stopped.value) {
        error.value = '流式结束但未收到结果'
      }
      return
    }
    if (isWorkflow.value) {
      liveStatus.value = '工作流启动…'
      wfExecId.value = ''
      await api.streamPost(
        `/runtime/workflows/${name}/executions?stream=true`,
        { input: JSON.parse(jsonInput.value || '{}') },
        (ev) => {
          if (!ev || !ev.type) return
          if (ev.type === 'execution_start' && ev.execution_id) {
            wfExecId.value = ev.execution_id
          }
          if (ev.type === 'wave' && Array.isArray(ev.ready)) {
            liveStatus.value = `运行中：${ev.ready.join(', ')}`
          }
          if (ev.type === 'node_end') {
            liveStatus.value = `节点 ${ev.node_id} → ${ev.status || 'done'}`
          }
          if (ev.type === 'done' && ev.execution) {
            result.value = { ok: true, action: 'workflow_execute', result: ev.execution }
            liveStatus.value = ev.state || ev.execution.state || 'done'
            wfExecId.value = ev.execution.id || wfExecId.value
          }
          if (ev.type === 'error') {
            error.value = ev.error || '执行失败'
            if (ev.execution) result.value = { ok: false, result: ev.execution }
          }
          if (ev.type === 'canceled') stopped.value = true
        },
        { signal: ctrl.signal }
      )
      return
    }
    let path = ''
    let payload = {}
    if (isTool.value) {
      path = `/runtime/tools/${name}/invoke`
      payload = { params: mode.value === 'form' ? collectToolParams() : JSON.parse(jsonInput.value || '{}') }
    } else if (isSkill.value) {
      path = `/runtime/skills/${name}/activate`
      payload = { context: textInput.value }
    } else {
      path = `/runtime/mcp/${name}/install`
      payload = { config: JSON.parse(jsonInput.value || '{}') }
    }
    result.value = await api.post(path, payload)
  } catch (e) {
    if (ctrl && (isAbortError(e) || ctrl.signal.aborted)) {
      stopped.value = true
    } else {
      error.value = e.message
    }
  } finally {
    if (ctrl && abortCtrl.value === ctrl) abortCtrl.value = null
    busy.value = false
  }
}

async function copyResult() {
  try {
    await navigator.clipboard.writeText(JSON.stringify(result.value, null, 2))
    copied.value = true
    setTimeout(() => (copied.value = false), 1500)
  } catch {
    copied.value = false
  }
}

async function connectMcp() {
  const cap = props.cap
  if (!cap) return
  mcpError.value = ''
  mcpConnecting.value = true
  try {
    const res = await api.post(`/runtime/mcp/${encodeURIComponent(cap.name)}/connect`)
    const r = res && res.result ? res.result : res || {}
    mcpConnected.value = !!r.connected
    mcpTools.value = r.tools || []
    if (!r.connected) mcpError.value = r.error || '连接失败'
    else if (mcpTools.value.length && !mcpSelected.value) {
      mcpSelected.value = mcpTools.value[0].name
    }
  } catch (e) {
    mcpError.value = e.message
  } finally {
    mcpConnecting.value = false
  }
}

async function callMcp() {
  const cap = props.cap
  if (!cap || !mcpSelected.value) return
  result.value = null
  error.value = ''
  busy.value = true
  try {
    const res = await api.post(`/runtime/mcp/${encodeURIComponent(cap.name)}/call`, {
      tool: mcpSelected.value,
      params: collectMcpParams()
    })
    result.value = res && res.result ? res.result : res
  } catch (e) {
    error.value = e.message
  } finally {
    busy.value = false
  }
}

const resultState = computed(() => {
  const r = result.value
  if (!r) return null
  // 兼容统一信封 {ok,action,capability,result} 与旧顶层字段
  const pick = (k) => (r[k] !== undefined ? r[k] : r.result ? r.result[k] : undefined)
  if (isTool.value) {
    const st = pick('status')
    return {
      ok: st === 'ok',
      label: st === 'ok' ? '调用成功' : '调用失败',
      extra: pick('execution') ? `执行方式：${pick('execution')}` : ''
    }
  }
  if (isAgentLike.value) {
    const mode = pick('mode')
    return {
      ok: mode === 'llm',
      label: mode === 'llm' ? '真实执行（LLM）' : '模拟执行',
      extra: `工具调用 ${pick('tool_calls') ?? 0} 次`
    }
  }
  if (isWorkflow.value) {
    const st = pick('state')
    return { ok: st === 'succeeded', label: `状态：${st}`, extra: pick('error') || '' }
  }
  if (isSkill.value) return { ok: !!pick('activated'), label: pick('activated') ? '已激活' : '激活失败', extra: '' }
  if (isMcp.value && pick('tool')) return { ok: true, label: `连接器工具：${pick('tool')}`, extra: '' }
  return { ok: !!pick('installed'), label: pick('installed') ? '已安装' : '安装失败', extra: '' }
})

function stepBadge(name) {
  if (name === 'skill') return { label: '技能', cls: 'badge-primary' }
  if (String(name).startsWith('mcp_')) return { label: '连接器', cls: 'badge-warning' }
  return { label: '工具', cls: 'badge' }
}
</script>

<template>
  <div v-if="show && cap" class="modal-mask" @click.self="emit('close')">
    <div class="modal panel">
      <div class="modal-header">
        <div>
          <h3 style="margin: 0">{{ title }}：{{ cap.name }}</h3>
          <div class="muted" style="font-size: 12px; margin-top: 4px">
            {{ TYPE_LABELS[cap.type] }} · v{{ cap.version }} · 试用（非生产主路径）
            <span v-if="cap.description" style="margin-left: 8px">{{ cap.description }}</span>
          </div>
        </div>
        <button class="modal-close" @click="emit('close')">✕</button>
      </div>

      <div v-if="error" class="alert alert-error">{{ error }}</div>

      <!-- 工具：Schema 表单 / JSON 两种模式 -->
      <template v-if="isTool">
        <div v-if="hasSchema" class="mode-bar">
          <button class="mode-btn" :class="{ active: mode === 'form' }" @click="mode = 'form'">参数表单</button>
          <button class="mode-btn" :class="{ active: mode === 'json' }" @click="switchMode('json')">JSON</button>
        </div>

        <div v-if="mode === 'form' && hasSchema" class="form-grid">
          <div v-for="(prop, name) in schema.properties" :key="name" class="field">
            <label>
              <code>{{ name }}</code>
              <span v-if="isRequired(name)" class="req">*</span>
              <span v-if="prop.description || prop.title" class="muted">（{{ prop.description || prop.title }}）</span>
            </label>
            <select v-if="Array.isArray(prop.enum)" v-model="params[name]" class="select">
              <option v-for="opt in prop.enum" :key="opt" :value="opt">{{ opt }}</option>
            </select>
            <label v-else-if="prop.type === 'boolean'" class="check-line">
              <input type="checkbox" v-model="params[name]" />
              <span>{{ params[name] ? '是' : '否' }}</span>
            </label>
            <input
              v-else-if="prop.type === 'number' || prop.type === 'integer'"
              v-model.number="params[name]"
              type="number"
              class="input"
            />
            <textarea
              v-else-if="isComplex(prop)"
              v-model="complexParams[name]"
              class="textarea"
              rows="3"
              spellcheck="false"
            ></textarea>
            <input v-else v-model="params[name]" class="input" :placeholder="prop.description || name" />
          </div>
        </div>

        <div v-else class="field">
          <label>参数 JSON</label>
          <textarea v-model="jsonInput" class="textarea" rows="8" spellcheck="false"></textarea>
        </div>
      </template>

      <!-- Agent / 项目 / 技能 -->
      <template v-else-if="isAgentLike || isSkill">
        <div v-if="isPlugin" class="muted" style="font-size: 13px; margin-bottom: 8px">
          将委派给能力包内主 Agent 执行；也可打开组件详情分别调试。
        </div>
        <div v-if="isPlugin && pluginComponents.length" class="plugin-comps" style="margin-bottom: 12px">
          <div
            v-for="c in pluginComponents"
            :key="c.capability_id"
            class="comp-row"
          >
            <span class="badge">{{ TYPE_LABELS[c.type] || c.type }}</span>
            <span>{{ c.name }}</span>
            <button
              v-if="c.capability_id"
              class="btn btn-sm"
              type="button"
              @click="emit('close'); router.push(`/capabilities/${c.capability_id}`)"
            >打开</button>
          </div>
        </div>
        <div class="field">
          <label>{{ isAgentLike ? '任务内容' : '任务上下文' }}</label>
          <textarea v-model="textInput" class="textarea" rows="6" :placeholder="isAgentLike ? '如：生成上月销售报表' : '如：写测试'"></textarea>
        </div>
      </template>

      <!-- MCP：连接 → 发现工具 → schema 表单调用（JSON 为高级） -->
      <template v-else-if="isMcp">
        <p class="muted" style="font-size: 13px; margin: 0 0 10px">
          市场代你当一次客户端：列出工具并填表调用。这只验证连接器能抓，不是一次完整问答。
        </p>
        <div class="flex mt-8" style="gap: 10px; align-items: center">
          <button class="btn btn-primary" :disabled="mcpConnecting" @click="connectMcp">
            {{ mcpConnecting ? '连接中…' : mcpConnected ? '重新连接并发现工具' : '连接并发现工具' }}
          </button>
          <span v-if="mcpConnected" class="badge badge-success">已连接</span>
          <span v-else-if="mcpConnecting" class="muted" style="font-size: 12px">正在连接…</span>
        </div>
        <div v-if="mcpError" class="alert alert-error mt-12">{{ mcpError }}</div>

        <template v-if="mcpTools.length">
          <div class="field mt-12">
            <label>选择工具</label>
            <select v-model="mcpSelected" class="select">
              <option value="">选择工具…</option>
              <option v-for="t in mcpTools" :key="t.name" :value="t.name">{{ t.name }}</option>
            </select>
          </div>
          <div v-if="selectedMcpTool?.description" class="muted mt-8" style="font-size: 12px">
            {{ selectedMcpTool.description }}
          </div>
          <template v-if="mcpSelected">
            <div v-if="mcpHasSchema" class="mode-bar mt-12">
              <button class="mode-btn" :class="{ active: mcpMode === 'form' }" type="button" @click="switchMcpMode('form')">参数表单</button>
              <button class="mode-btn" :class="{ active: mcpMode === 'json' }" type="button" @click="switchMcpMode('json')">JSON（高级）</button>
            </div>
            <div v-if="mcpMode === 'form' && mcpHasSchema" class="form-grid">
              <div v-for="(prop, name) in mcpToolSchema.properties" :key="name" class="field">
                <label>
                  <code>{{ name }}</code>
                  <span v-if="isMcpRequired(name)" class="req">*</span>
                  <span v-if="prop.description || prop.title" class="muted">（{{ prop.description || prop.title }}）</span>
                </label>
                <select v-if="Array.isArray(prop.enum)" v-model="mcpFormParams[name]" class="select">
                  <option v-for="opt in prop.enum" :key="opt" :value="opt">{{ opt }}</option>
                </select>
                <label v-else-if="prop.type === 'boolean'" class="check-line">
                  <input type="checkbox" v-model="mcpFormParams[name]" />
                  <span>{{ mcpFormParams[name] ? '是' : '否' }}</span>
                </label>
                <input
                  v-else-if="prop.type === 'number' || prop.type === 'integer'"
                  v-model.number="mcpFormParams[name]"
                  type="number"
                  class="input"
                />
                <textarea
                  v-else-if="isComplex(prop)"
                  v-model="mcpComplexParams[name]"
                  class="textarea"
                  rows="3"
                  spellcheck="false"
                ></textarea>
                <input v-else v-model="mcpFormParams[name]" class="input" :placeholder="prop.description || name" />
              </div>
            </div>
            <div v-else class="field mt-12">
              <label>参数 JSON</label>
              <textarea v-model="mcpParams" class="textarea" rows="6" spellcheck="false"></textarea>
            </div>
            <button class="btn btn-primary mt-12" :disabled="busy" @click="callMcp">
              {{ busy ? '调用中…' : '调用工具' }}
            </button>
          </template>
        </template>
        <div v-else-if="mcpConnected" class="muted mt-12" style="font-size: 13px">该连接器没有暴露工具</div>
      </template>

      <!-- 工作流：JSON 入参 -->
      <template v-else>
        <div class="field">
          <label>入参 JSON</label>
          <textarea v-model="jsonInput" class="textarea" rows="8" spellcheck="false"></textarea>
        </div>
      </template>

      <div class="modal-foot">
        <span class="muted" style="font-size: 12px">调用会计入用量；需为管理员、能力作者或已加入者</span>
        <div class="flex" style="gap: 10px">
          <button class="btn" @click="emit('close')">关闭</button>
          <button v-if="busy && (isAgentLike || isWorkflow)" class="btn" type="button" @click="stopRun">停止</button>
          <button v-if="!isMcp" class="btn btn-primary" :disabled="busy" @click="run">{{ busy ? '执行中…' : '执行' }}</button>
        </div>
      </div>

      <div v-if="stopped && !error && !busy" class="muted mt-12" style="font-size: 13px">已停止</div>
      <div
        v-if="(isAgentLike || isWorkflow) && (busy || stopped || liveStatus || liveReasoning || liveTools.length || liveOutput) && !result"
        class="result mt-16"
      >
        <div class="flex-between">
          <h4 style="margin: 0">
            <template v-if="busy">执行中</template>
            <template v-else-if="stopped">已停止</template>
            <template v-else>执行中</template>
            {{ liveRound ? ` · 第 ${liveRound} 轮` : '' }}{{ liveStatus ? ` · ${liveStatus}` : '' }}
          </h4>
          <span class="muted" style="font-size: 12px">流式推送</span>
        </div>
        <details v-if="liveReasoning" class="mt-12" open>
          <summary class="muted" style="cursor: pointer; font-size: 12px">思考过程</summary>
          <pre class="step-result">{{ liveReasoning }}</pre>
        </details>
        <div v-if="liveTools.length" class="steps mt-12">
          <div v-for="(t, i) in liveTools" :key="'live-tool-' + i" class="step">
            <div class="step-head">
              <span class="step-no">{{ i + 1 }}</span>
              <span class="badge" :class="stepBadge(t.name).cls">{{ stepBadge(t.name).label }}</span>
              <code>{{ t.name }}</code>
              <span class="muted">{{ t.pending ? '执行中…' : '完成' }}</span>
            </div>
            <pre v-if="t.arguments && t.arguments !== '{}'" class="step-args">{{ t.arguments }}</pre>
            <pre v-if="t.result" class="step-result">{{ t.result }}</pre>
          </div>
        </div>
        <pre v-if="liveOutput" class="step-result mt-12">{{ liveOutput }}</pre>
      </div>

      <div v-if="result" class="result mt-16">
        <div class="flex-between">
          <h4 style="margin: 0">执行结果</h4>
          <div class="flex" style="gap: 10px">
            <span class="badge" :class="resultState.ok ? 'badge-success' : 'badge-danger'">{{ resultState.label }}</span>
            <span v-if="resultState.extra" class="muted" style="font-size: 12px">{{ resultState.extra }}</span>
            <button class="btn btn-sm" @click="copyResult">{{ copied ? '已复制' : '复制' }}</button>
          </div>
        </div>
        <details v-if="isAgentLike && liveReasoning" class="mt-12">
          <summary class="muted" style="cursor: pointer; font-size: 12px">思考过程</summary>
          <pre class="step-result">{{ liveReasoning }}</pre>
        </details>
        <div v-if="isAgentLike && result.steps && result.steps.length" class="steps mt-16">
          <h4 style="margin: 0 0 10px">执行过程（{{ result.steps.length }} 步）</h4>
          <div v-for="(s, i) in result.steps" :key="i" class="step">
            <template v-if="s.kind === 'call'">
              <div class="step-head">
                <span class="step-no">{{ i + 1 }}</span>
                <span class="badge" :class="stepBadge(s.name).cls">{{ stepBadge(s.name).label }}</span>
                <code>{{ s.name }}</code>
              </div>
              <pre v-if="s.arguments && s.arguments !== '{}'" class="step-args">{{ s.arguments }}</pre>
            </template>
            <template v-else-if="s.kind === 'result'">
              <div class="step-head"><span class="step-no dim">↳</span><span class="muted">返回</span></div>
              <pre class="step-result">{{ s.result }}</pre>
            </template>
            <template v-else>
              <div class="step-head"><span class="step-no">{{ i + 1 }}</span><span class="badge badge-success">最终输出</span></div>
              <pre class="step-result">{{ s.output }}</pre>
            </template>
          </div>
        </div>
        <pre class="json-pre mt-8">{{ JSON.stringify(result, null, 2) }}</pre>
      </div>
    </div>
  </div>
</template>

<style scoped>
.modal-mask {
  position: fixed; inset: 0; background: var(--overlay, rgba(15, 23, 42, 0.45)); z-index: 100;
  display: flex; align-items: center; justify-content: center; padding: 20px;
}
.modal {
  width: 720px; max-width: 100%; max-height: 90vh; overflow: auto;
  box-shadow: 0 24px 64px rgba(0,0,0,.55);
}
.modal-header { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; margin-bottom: 16px; }
.modal-close { background: none; border: none; color: var(--muted); font-size: 16px; cursor: pointer; }
.modal-close:hover { color: var(--text); }
.mode-bar { display: flex; gap: 4px; margin-bottom: 14px; }
.mode-btn {
  background: none; border: 1px solid var(--border); color: var(--muted);
  padding: 5px 14px; border-radius: 8px; cursor: pointer; font-size: 13px;
}
.mode-btn.active { color: var(--primary); border-color: var(--primary); background: rgba(79,140,255,.1); }
.form-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
.field { display: flex; flex-direction: column; gap: 6px; }
.field label { font-size: 13px; color: var(--muted); }
.field label code { color: var(--text); }
.req { color: var(--danger); margin-left: 2px; }
.check-line { display: flex; align-items: center; gap: 8px; cursor: pointer; }
.modal-foot { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin-top: 18px; }
.result { border-top: 1px solid var(--border); padding-top: 16px; }
.json-pre {
  background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px;
  padding: 12px; font-size: 12px; overflow: auto; max-height: 320px; white-space: pre-wrap;
}
.steps { border-top: 1px solid var(--border); padding-top: 14px; }
.step { margin-bottom: 10px; }
.step-head { display: flex; align-items: center; gap: 8px; font-size: 13px; }
.step-no {
  width: 20px; height: 20px; border-radius: 50%; background: rgba(79,140,255,.15);
  color: var(--primary); display: inline-flex; align-items: center; justify-content: center;
  font-size: 11px; flex: none;
}
.step-no.dim { background: var(--panel-2); color: var(--muted); }
.step-args, .step-result {
  margin: 6px 0 0 28px; background: var(--panel-2); border: 1px solid var(--border);
  border-radius: 8px; padding: 8px 10px; font-size: 12px; white-space: pre-wrap;
  max-height: 180px; overflow: auto;
}
.comp-row {
  display: flex; align-items: center; gap: 8px; margin-bottom: 6px; font-size: 13px;
}
@media (max-width: 700px) {
  .form-grid { grid-template-columns: 1fr; }
}
</style>
