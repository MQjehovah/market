<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { api } from '../api'
import { formatDate } from '../utils/format'

/**
 * 治理后台 · 工作流运行台：全局列表 / 24h 汇总 / 详情（timeline + OBO）。
 */

const STATE_OPTS = [
  { value: '', label: '全部状态' },
  { value: 'running', label: '运行中' },
  { value: 'waiting', label: '待审批' },
  { value: 'succeeded', label: '成功' },
  { value: 'failed', label: '失败' },
  { value: 'canceled', label: '已取消' }
]

const STATE_CLASS = {
  running: 'badge-primary',
  waiting: 'badge-warn',
  succeeded: 'badge-success',
  failed: 'badge-danger',
  canceled: 'badge-muted',
  pending: 'badge-muted'
}

const summary = ref(null)
const rows = ref([])
const error = ref('')
const loading = ref(false)
const stateFilter = ref('')
const selectedId = ref('')
const detail = ref(null)
const detailLoading = ref(false)

const selected = computed(() => rows.value.find((r) => r.id === selectedId.value) || null)

function fmtMs(ms) {
  const n = Number(ms)
  if (!Number.isFinite(n) || n < 0) return '—'
  if (n < 1000) return `${n}ms`
  return `${(n / 1000).toFixed(1)}s`
}

function stateLabel(s) {
  return STATE_OPTS.find((o) => o.value === s)?.label || s || '—'
}

async function loadSummary() {
  try {
    summary.value = await api.get('/admin/workflow-executions/summary')
  } catch {
    summary.value = null
  }
}

async function loadList() {
  loading.value = true
  error.value = ''
  try {
    const q = new URLSearchParams({ limit: '80' })
    if (stateFilter.value) q.set('state', stateFilter.value)
    const res = await api.get(`/admin/workflow-executions?${q}`)
    rows.value = res?.executions || []
    if (selectedId.value && !rows.value.some((r) => r.id === selectedId.value)) {
      selectedId.value = ''
      detail.value = null
    }
  } catch (e) {
    error.value = e.message || String(e)
    rows.value = []
  } finally {
    loading.value = false
  }
}

async function openDetail(id) {
  selectedId.value = id
  detailLoading.value = true
  detail.value = null
  try {
    detail.value = await api.get(`/admin/workflow-executions/${id}`)
  } catch (e) {
    error.value = e.message || String(e)
  } finally {
    detailLoading.value = false
  }
}

async function refresh() {
  await Promise.all([loadSummary(), loadList()])
  if (selectedId.value) await openDetail(selectedId.value)
}

watch(stateFilter, () => {
  loadList()
})

onMounted(refresh)

const timeline = computed(() => detail.value?.execution?.timeline || [])
const metrics = computed(() => detail.value?.execution?.node_metrics || {})
const oboCalls = computed(() => detail.value?.obo_calls || [])
const exec = computed(() => detail.value?.execution || null)
const endOut = computed(() => exec.value?.outputs?.end || exec.value?.outputs || {})
const nodeOutputs = computed(() => exec.value?.node_outputs || {})

/**
 * 运行列表/详情按 workflow.json 的 display 声明渲染 end 输出：
 *   "display": { "title": "工单 {ticket_id} · {label}", "fields": [{ "key": "...", "label": "...", "format": "text|pre|json" }] }
 * 未声明时列表只显示元信息，详情回退原始输出 JSON。
 */
function outputValueText(v) {
  if (v == null) return ''
  if (Array.isArray(v)) {
    return v
      .map((x) => (typeof x === 'string' ? x : JSON.stringify(x)))
      .join('\n')
  }
  if (typeof v === 'object') {
    try {
      return JSON.stringify(v, null, 2)
    } catch {
      return String(v)
    }
  }
  return String(v)
}

function rowEndOutputs(r) {
  if (r?.end_outputs && typeof r.end_outputs === 'object') return r.end_outputs
  const outs = r?.outputs || {}
  return outs.end && typeof outs.end === 'object' ? outs.end : outs || {}
}

function rowDisplay(r) {
  const d = r?.display
  return d && typeof d === 'object' ? d : {}
}

function renderDisplayTitle(tpl, out) {
  const text = String(tpl || '').trim()
  if (!text) return ''
  return text
    .replace(/\{([A-Za-z0-9_.-]+)\}/g, (_, k) => outputValueText(out?.[k]).split('\n')[0].trim())
    .replace(/\s*[·|/\-]\s*$/, '')
    .replace(/^\s*[·|/\-]+\s*/, '')
    .replace(/\s{2,}/g, ' ')
    .trim()
}

function displayFields(config, out) {
  const fields = Array.isArray(config?.fields) ? config.fields : []
  const rows = []
  for (const f of fields) {
    if (!f || !f.key) continue
    const text = outputValueText(out?.[f.key]).trim()
    if (!text) continue
    const declared = String(f.format || 'auto').toLowerCase()
    const format =
      declared && declared !== 'auto'
        ? declared
        : text.includes('\n') || text.length > 120
          ? 'pre'
          : 'text'
    rows.push({ key: f.key, label: f.label || f.key, text, format })
  }
  return rows
}

function rowTitle(r) {
  return renderDisplayTitle(rowDisplay(r).title, rowEndOutputs(r))
}

function rowFields(r) {
  return displayFields(rowDisplay(r), rowEndOutputs(r))
}

const detailDisplayFields = computed(() => {
  const cfg = detail.value?.display || {}
  return displayFields(cfg, endOut.value || {})
})

function pretty(value) {
  try {
    return JSON.stringify(value, null, 2)
  } catch {
    return String(value)
  }
}
</script>

<template>
  <section class="wf-runs">
    <div class="toolbar">
      <div class="filters">
        <select v-model="stateFilter" class="input">
          <option v-for="o in STATE_OPTS" :key="o.value || 'all'" :value="o.value">{{ o.label }}</option>
        </select>
        <button class="btn" type="button" :disabled="loading" @click="refresh">刷新</button>
      </div>
      <div v-if="summary" class="summary">
        <span class="chip">24h 共 {{ summary.total }}</span>
        <span class="chip run">运行 {{ summary.running }}</span>
        <span class="chip wait">等待 {{ summary.waiting }}</span>
        <span class="chip ok">成功 {{ summary.succeeded }}</span>
        <span class="chip bad">失败 {{ summary.failed }}</span>
        <span class="chip">取消 {{ summary.canceled }}</span>
        <span class="chip">P50 {{ fmtMs(summary.duration_p50_ms) }}</span>
      </div>
    </div>

    <div v-if="error" class="alert alert-error">{{ error }}</div>

    <div class="desk">
      <div class="list panel">
        <div class="list-head">
          <strong>最近运行</strong>
          <span class="muted">{{ loading ? '加载中…' : `${rows.length} 条` }}</span>
        </div>
        <div v-if="!rows.length && !loading" class="empty muted">暂无执行记录</div>
        <button
          v-for="r in rows"
          :key="r.id"
          type="button"
          class="row"
          :class="{ active: r.id === selectedId }"
          @click="openDetail(r.id)"
        >
          <div class="row-top">
            <span class="name">{{ r.workflow_name || r.workflow_id }}</span>
            <span class="badge" :class="STATE_CLASS[r.state] || 'badge-muted'">{{ stateLabel(r.state) }}</span>
          </div>
          <div class="row-meta muted">
            <span v-if="rowTitle(r)" class="row-title">{{ rowTitle(r) }}</span>
            <span>{{ fmtMs(r.duration_ms) }}</span>
            <span v-if="r.failed_node_id">失败节点 {{ r.failed_node_id }}</span>
            <span>{{ formatDate(r.created_at || r.started_at) }}</span>
          </div>
          <div v-for="f in rowFields(r)" :key="f.key" class="row-brief">
            <span class="k">{{ f.label }}</span>
            <pre v-if="f.format === 'pre' || f.format === 'json' || f.format === 'code'" class="row-pre">{{ f.text }}</pre>
            <span v-else class="row-text">{{ f.text }}</span>
          </div>
          <div v-if="r.error" class="row-err">{{ r.error }}</div>
        </button>
      </div>

      <div class="detail panel">
        <div v-if="!selectedId" class="empty muted">选择左侧一条查看时间线与节点耗时</div>
        <div v-else-if="detailLoading" class="muted">加载详情…</div>
        <template v-else-if="exec">
          <div class="detail-head">
            <div>
              <h3>{{ selected?.workflow_name || exec.workflow_name || '工作流' }}</h3>
              <div class="muted mono">{{ exec.id }}</div>
            </div>
            <span class="badge" :class="STATE_CLASS[exec.state] || 'badge-muted'">{{ stateLabel(exec.state) }}</span>
          </div>
          <div class="kv">
            <div><span class="k">耗时</span><span>{{ fmtMs(exec.duration_ms) }}</span></div>
            <div v-if="exec.failed_node_id"><span class="k">失败节点</span><span>{{ exec.failed_node_id }}</span></div>
            <div v-if="exec.parent_execution_id">
              <span class="k">父执行</span>
              <button type="button" class="linkish" @click="openDetail(exec.parent_execution_id)">{{ exec.parent_execution_id }}</button>
            </div>
            <div v-if="exec.error"><span class="k">错误</span><span class="err">{{ exec.error }}</span></div>
          </div>

          <h4>输出摘要</h4>
          <div v-if="detailDisplayFields.length" class="wf-output">
            <div v-for="f in detailDisplayFields" :key="f.key" class="wf-field">
              <span class="k">{{ f.label }}</span>
              <pre v-if="f.format === 'pre' || f.format === 'json' || f.format === 'code'" class="mono out-pre">{{ f.text }}</pre>
              <span v-else>{{ f.text }}</span>
            </div>
          </div>
          <div v-else-if="endOut && Object.keys(endOut).length" class="wf-output">
            <div class="muted">工作流未声明 display 展示配置，可在下方查看完整输出 JSON。</div>
          </div>
          <div v-if="endOut && Object.keys(endOut).length" class="wf-output">
            <details class="raw-out">
              <summary>完整输出 JSON</summary>
              <pre class="mono out-pre">{{ pretty(endOut) }}</pre>
            </details>
          </div>
          <div v-if="!(endOut && Object.keys(endOut).length)" class="muted">无输出</div>
          <details v-if="Object.keys(nodeOutputs).length" class="raw-out">
            <summary>各节点输出（ticket / comments / assess / conclude / parse / evidence）</summary>
            <pre class="mono out-pre">{{ pretty(nodeOutputs) }}</pre>
          </details>

          <h4>节点耗时</h4>
          <div v-if="!Object.keys(metrics).length" class="muted">无节点指标</div>
          <table v-else class="tbl">
            <thead>
              <tr><th>节点</th><th>类型</th><th>状态</th><th>耗时</th><th>重试</th></tr>
            </thead>
            <tbody>
              <tr v-for="(m, nid) in metrics" :key="nid">
                <td class="mono">{{ nid }}</td>
                <td>{{ m.type || '—' }}</td>
                <td>{{ m.status || '—' }}</td>
                <td>{{ fmtMs(m.duration_ms) }}</td>
                <td>{{ m.attempts || 1 }}</td>
              </tr>
            </tbody>
          </table>

          <h4>时间线</h4>
          <ol v-if="timeline.length" class="tl">
            <li v-for="(ev, i) in timeline" :key="i">
              <span class="t">{{ ev.type }}</span>
              <span v-if="ev.node_id" class="mono">{{ ev.node_id }}</span>
              <span v-if="ev.status" class="muted">{{ ev.status }}</span>
              <span v-if="ev.duration_ms" class="muted">{{ fmtMs(ev.duration_ms) }}</span>
              <span v-if="ev.error" class="err">{{ ev.error }}</span>
            </li>
          </ol>
          <div v-else class="muted">无时间线</div>

          <h4>关联 OBO（知识检索）</h4>
          <div v-if="!oboCalls.length" class="muted">无 OBO 记录</div>
          <table v-else class="tbl">
            <thead>
              <tr><th>目标</th><th>结果</th><th>命中</th><th>耗时</th><th>查询</th></tr>
            </thead>
            <tbody>
              <tr v-for="c in oboCalls" :key="c.id">
                <td class="mono">{{ c.target }}</td>
                <td>{{ c.ok ? 'ok' : 'fail' }}</td>
                <td>{{ c.hit_count }}</td>
                <td>{{ fmtMs(c.duration_ms) }}</td>
                <td>{{ c.query_preview || '—' }}</td>
              </tr>
            </tbody>
          </table>
        </template>
      </div>
    </div>
  </section>
</template>

<style scoped>
.wf-runs { display: flex; flex-direction: column; gap: 12px; }
.toolbar { display: flex; flex-wrap: wrap; gap: 12px; align-items: center; justify-content: space-between; }
.filters { display: flex; gap: 8px; align-items: center; }
.filters .input { min-width: 140px; }
.summary { display: flex; flex-wrap: wrap; gap: 6px; }
.chip {
  font-size: 12px;
  padding: 3px 8px;
  border-radius: 999px;
  border: 1px solid var(--border);
  background: var(--panel);
}
.chip.run { border-color: rgba(79, 140, 255, 0.5); }
.chip.wait { border-color: rgba(217, 119, 6, 0.5); }
.chip.ok { border-color: rgba(22, 163, 74, 0.45); }
.chip.bad { border-color: rgba(220, 38, 38, 0.45); }
.desk {
  display: grid;
  grid-template-columns: minmax(320px, 460px) 1fr;
  gap: 12px;
  min-height: 480px;
}
@media (max-width: 960px) {
  .desk { grid-template-columns: 1fr; }
}
.panel {
  border: 1px solid var(--border);
  border-radius: 10px;
  background: var(--panel);
  padding: 12px;
  overflow: auto;
  max-height: calc(100vh - 220px);
}
.list-head { display: flex; justify-content: space-between; margin-bottom: 8px; }
.row {
  display: block;
  width: 100%;
  text-align: left;
  border: 1px solid transparent;
  background: transparent;
  color: inherit;
  border-radius: 8px;
  padding: 10px;
  cursor: pointer;
  margin-bottom: 4px;
}
.row:hover { background: rgba(127, 127, 127, 0.08); }
.row.active { border-color: var(--primary); background: rgba(79, 140, 255, 0.08); }
.row-top { display: flex; justify-content: space-between; gap: 8px; align-items: center; }
.name { font-weight: 600; }
.row-meta { display: flex; flex-wrap: wrap; gap: 8px; font-size: 12px; margin-top: 4px; }
.row-err { color: #dc2626; font-size: 12px; margin-top: 4px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.row-title { font-weight: 600; color: var(--text, inherit); }
.row-brief { display: flex; align-items: flex-start; gap: 6px; margin-top: 6px; font-size: 12px; text-align: left; }
.row-brief .k { color: var(--muted); flex: 0 0 auto; min-width: 48px; }
.row-text { flex: 1; min-width: 0; white-space: pre-wrap; word-break: break-word; }
.row-pre {
  flex: 1;
  min-width: 0;
  margin: 0;
  padding: 6px 8px;
  background: rgba(127, 127, 127, 0.08);
  border: 1px solid var(--border);
  border-radius: 6px;
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 11px;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 160px;
  overflow: auto;
}
.detail-head { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; margin-bottom: 12px; }
.detail-head h3 { margin: 0 0 4px; }
.mono { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; font-size: 12px; }
.kv { display: grid; gap: 6px; margin-bottom: 16px; font-size: 13px; }
.kv .k { color: var(--muted); margin-right: 8px; min-width: 64px; display: inline-block; }
.kv .err, .err { color: #dc2626; }
h4 { margin: 16px 0 8px; font-size: 13px; }
.tbl { width: 100%; border-collapse: collapse; font-size: 12px; }
.tbl th, .tbl td { border-bottom: 1px solid var(--border); padding: 6px 8px; text-align: left; vertical-align: top; }
.tl { margin: 0; padding-left: 18px; font-size: 12px; }
.tl li { margin-bottom: 4px; }
.tl .t { font-weight: 600; margin-right: 6px; }
.empty { padding: 24px 8px; }
.linkish {
  border: none;
  background: none;
  color: var(--primary);
  cursor: pointer;
  padding: 0;
  font: inherit;
  text-decoration: underline;
}
.badge-warn { background: rgba(217, 119, 6, 0.15); color: #d97706; }
.badge-muted { background: rgba(100, 116, 139, 0.15); color: #64748b; }
.wf-output { display: flex; flex-direction: column; gap: 8px; font-size: 12px; }
.wf-output .k { color: var(--muted); margin-right: 8px; min-width: 56px; display: inline-block; vertical-align: top; }
.wf-conclusion, .wf-evidence, .kv-item, .wf-field { display: flex; align-items: flex-start; gap: 4px; }
.wf-field .out-pre, .wf-evidence .out-pre { flex: 1; margin: 0; }
.out-pre { white-space: pre-wrap; word-break: break-word; background: rgba(127, 127, 127, 0.08); border: 1px solid var(--border); border-radius: 6px; padding: 8px; max-height: 260px; overflow: auto; }
.raw-out { margin-top: 4px; }
.raw-out summary { cursor: pointer; color: var(--primary); font-size: 12px; margin-bottom: 4px; }
</style>
