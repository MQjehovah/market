<template>
  <div>
    <div v-if="error" class="alert alert-error">{{ error }}</div>
    <div v-if="notice" class="alert alert-success">{{ notice }}</div>

    <div class="panel">
      <div class="panel-head">
        <div>
          <h3 style="margin: 0">LLM 模块</h3>
          <p class="muted small" style="margin: 4px 0 0">
            底层 Runtime 能力模块（与 agent loop/context 同层），只登记 Gateway 模型目录元数据；不是 tool/mcp 市场能力。
          </p>
        </div>
        <button class="btn btn-sm" type="button" @click="load">刷新</button>
      </div>
      <table class="table">
        <thead>
          <tr><th>名称</th><th>Gateway 模型</th><th>上下文窗口</th><th>能力</th><th>状态</th><th>操作</th></tr>
        </thead>
        <tbody>
          <tr v-for="m in modules" :key="m.id">
            <td>
              <div><strong>{{ m.display_name || m.name }}</strong></div>
              <div class="muted small">{{ m.name }}</div>
            </td>
            <td><code>{{ m.model }}</code></td>
            <td>{{ m.context_window || '-' }}</td>
            <td class="small">
              工具 {{ m.supports_tools ? '✓' : '✗' }} / 流式 {{ m.supports_streaming ? '✓' : '✗' }}
            </td>
            <td>
              <span class="badge" :class="m.enabled ? 'badge-ok' : 'badge-muted'">{{ m.enabled ? '启用' : '停用' }}</span>
            </td>
            <td>
              <button v-if="m.enabled" class="btn btn-sm" type="button" @click="disable(m)">停用</button>
              <button v-else class="btn btn-sm" type="button" @click="enable(m)">启用</button>
            </td>
          </tr>
        </tbody>
      </table>
      <p v-if="!modules.length" class="muted small">暂无 LLM 模块，请在下方登记 Gateway 模型。</p>
    </div>

    <div class="panel">
      <h3>登记 LLM 模块</h3>
      <div class="field-row">
        <div class="field">
          <label>模块名（唯一）</label>
          <input v-model="form.name" class="input" placeholder="例如 deepseek-default" />
        </div>
        <div class="field">
          <label>显示名</label>
          <input v-model="form.display_name" class="input" placeholder="例如 DeepSeek 默认模块" />
        </div>
      </div>
      <div class="field-row">
        <div class="field">
          <label>Gateway 模型 ID</label>
          <input v-model="form.model" class="input" placeholder="deepseek-flash" />
        </div>
        <div class="field">
          <label>Provider</label>
          <input v-model="form.provider" class="input" placeholder="gateway" />
        </div>
        <div class="field">
          <label>上下文窗口</label>
          <input v-model.number="form.context_window" type="number" min="0" class="input" />
        </div>
      </div>
      <div class="field">
        <label>描述</label>
        <input v-model="form.description" class="input" />
      </div>
      <div class="field-row">
        <label><input v-model="form.supports_tools" type="checkbox" /> 支持工具调用</label>
        <label><input v-model="form.supports_streaming" type="checkbox" /> 支持流式输出</label>
      </div>
      <button class="btn btn-primary" type="button" :disabled="saving" @click="create">
        {{ saving ? '登记中…' : '登记模块' }}
      </button>
    </div>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { api, ApiError } from '../api'

const modules = ref([])
const error = ref('')
const notice = ref('')
const saving = ref(false)
const form = reactive({
  name: '',
  display_name: '',
  description: '',
  model: '',
  provider: 'gateway',
  context_window: 128000,
  supports_tools: true,
  supports_streaming: true
})

function describeError(err) {
  return err instanceof ApiError ? err.message : (err?.message || '请求失败')
}

async function load() {
  error.value = ''
  try {
    modules.value = await api.get('/admin/llm-modules')
  } catch (err) {
    error.value = describeError(err)
  }
}

async function create() {
  error.value = ''
  notice.value = ''
  if (!form.name.trim() || !form.model.trim()) {
    error.value = '请填写模块名和 Gateway 模型 ID'
    return
  }
  saving.value = true
  try {
    await api.post('/admin/llm-modules', {
      ...form,
      name: form.name.trim(),
      model: form.model.trim(),
      display_name: form.display_name.trim() || form.name.trim()
    })
    notice.value = 'LLM 模块已登记（已校验 Gateway 模型目录）'
    form.name = ''
    form.display_name = ''
    form.description = ''
    await load()
  } catch (err) {
    error.value = describeError(err)
  } finally {
    saving.value = false
  }
}

async function disable(m) {
  error.value = ''
  try {
    await api.delete(`/admin/llm-modules/${m.id}`)
    notice.value = `已停用 ${m.name}`
    await load()
  } catch (err) {
    error.value = describeError(err)
  }
}

async function enable(m) {
  error.value = ''
  try {
    await api.patch(`/admin/llm-modules/${m.id}`, { enabled: true })
    notice.value = `已启用 ${m.name}`
    await load()
  } catch (err) {
    error.value = describeError(err)
  }
}

onMounted(load)
</script>

<style scoped>
.panel-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; margin-bottom: 10px; }
.field-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; align-items: end; }
.small { font-size: 12px; }
</style>
