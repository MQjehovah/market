<template>
  <section class="tool-admin">
    <div v-if="error" class="alert alert-error mb-12">{{ error }}</div>

    <div class="panel">
      <div class="flex-between flex-wrap" style="gap: 12px; align-items: flex-end">
        <div>
          <h3 style="margin: 0 0 4px">工具调用策略</h3>
          <p class="muted small" style="margin: 0">
            按 Agent + 工具名控制 allow / deny / require_approval；工具名支持 * 通配，特定 Agent 优先于全局。
          </p>
        </div>
        <button class="btn" type="button" :disabled="loading" @click="load">刷新</button>
      </div>

      <div class="form-row mt-12">
        <input v-model="form.agent_name" class="input" placeholder="Agent 名称（留空=全局）" />
        <input v-model="form.tool_name" class="input" placeholder="工具名（如 skill 或 mcp_im_*）" />
        <select v-model="form.effect" class="select">
          <option value="allow">allow（允许）</option>
          <option value="deny">deny（禁止）</option>
          <option value="require_approval">require_approval（需审批）</option>
        </select>
        <button class="btn btn-primary" type="button" :disabled="saving || !form.tool_name.trim()" @click="save">
          {{ saving ? '保存中…' : '保存策略' }}
        </button>
      </div>

      <table v-if="policies.length" class="table mt-12">
        <thead>
          <tr>
            <th>Agent</th>
            <th>工具</th>
            <th>效果</th>
            <th>状态</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="p in policies" :key="p.id">
            <td>{{ p.agent_name || '全部 Agent' }}</td>
            <td><code>{{ p.tool_name }}</code></td>
            <td><span class="badge" :class="'effect-' + p.effect">{{ effectLabel(p.effect) }}</span></td>
            <td>{{ p.enabled ? '启用' : '停用' }}</td>
            <td class="actions">
              <button class="btn btn-sm" type="button" @click="edit(p)">编辑</button>
              <button class="btn btn-sm btn-danger" type="button" @click="remove(p)">删除</button>
            </td>
          </tr>
        </tbody>
      </table>
      <div v-else-if="!loading" class="muted mt-12">暂无工具策略（默认全部允许）。</div>
    </div>

    <div class="panel mt-16">
      <h3 style="margin: 0 0 8px">最近工具调用审计</h3>
      <div v-if="!invocations.length" class="muted small">暂无工具调用记录。</div>
      <table v-else class="table">
        <thead>
          <tr>
            <th>时间</th>
            <th>Agent</th>
            <th>工具</th>
            <th>状态</th>
            <th>耗时</th>
            <th>错误/结果摘要</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in invocations.slice(0, 50)" :key="row.id">
            <td class="muted small">{{ formatDate(row.created_at) }}</td>
            <td>{{ row.agent_name }}</td>
            <td><code>{{ row.tool_name }}</code></td>
            <td><span class="badge" :class="'status-' + row.status">{{ row.status }}</span></td>
            <td>{{ row.duration_ms }} ms</td>
            <td class="preview">{{ row.error || row.result_preview }}</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="panel mt-16">
      <h3 style="margin: 0 0 8px">最近审批记录</h3>
      <div v-if="!approvals.length" class="muted small">暂无工具审批记录。</div>
      <table v-else class="table">
        <thead>
          <tr>
            <th>时间</th>
            <th>Agent</th>
            <th>工具</th>
            <th>状态</th>
            <th>意见</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in approvals.slice(0, 50)" :key="row.id">
            <td class="muted small">{{ formatDate(row.created_at) }}</td>
            <td>{{ row.agent_name }}</td>
            <td><code>{{ row.tool_name }}</code></td>
            <td><span class="badge" :class="'status-' + row.status">{{ row.status }}</span></td>
            <td class="preview">{{ row.comment }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </section>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { api, ApiError } from '../api'
import { formatDate } from '../utils/format'

const policies = ref([])
const invocations = ref([])
const approvals = ref([])
const loading = ref(false)
const saving = ref(false)
const error = ref('')
const form = reactive({ agent_name: '', tool_name: '', effect: 'require_approval', enabled: true })

function effectLabel(effect) {
  if (effect === 'deny') return '禁止'
  if (effect === 'require_approval') return '需审批'
  return '允许'
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const [p, inv, appr] = await Promise.all([
      api.get('/admin/tool-policies'),
      api.get('/admin/tool-invocations?limit=100'),
      api.get('/admin/tool-approvals?limit=100')
    ])
    policies.value = p || []
    invocations.value = inv || []
    approvals.value = appr || []
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : '加载失败'
  } finally {
    loading.value = false
  }
}

function edit(row) {
  form.agent_name = row.agent_name || ''
  form.tool_name = row.tool_name || ''
  form.effect = row.effect || 'allow'
  form.enabled = row.enabled !== false
}

async function save() {
  if (!form.tool_name.trim()) return
  saving.value = true
  error.value = ''
  try {
    await api.put('/admin/tool-policies', {
      agent_name: form.agent_name.trim(),
      tool_name: form.tool_name.trim(),
      effect: form.effect,
      enabled: form.enabled !== false
    })
    await load()
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : '保存失败'
  } finally {
    saving.value = false
  }
}

async function remove(row) {
  error.value = ''
  try {
    await api.delete(`/admin/tool-policies/${row.id}`)
    await load()
  } catch (err) {
    error.value = err instanceof ApiError ? err.message : '删除失败'
  }
}

onMounted(load)
</script>

<style scoped>
.small { font-size: 12px; }
.form-row { display: grid; grid-template-columns: 1fr 1fr 1fr auto; gap: 8px; }
.table { width: 100%; border-collapse: collapse; font-size: 13px; }
.table th, .table td { padding: 8px 6px; border-bottom: 1px solid var(--border, #e5e7eb); text-align: left; vertical-align: top; }
.actions { display: flex; gap: 6px; }
.preview { max-width: 280px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; color: #64748b; }
.badge { display: inline-block; padding: 2px 6px; border-radius: 6px; font-size: 12px; background: #eef2f7; }
.effect-deny, .status-denied, .status-rejected, .status-error { background: #fee2e2; color: #b91c1c; }
.effect-require_approval, .status-pending { background: #fef3c7; color: #92400e; }
.status-approved, .status-ok { background: #dcfce7; color: #166534; }
@media (max-width: 760px) {
  .form-row { grid-template-columns: 1fr; }
}
</style>
