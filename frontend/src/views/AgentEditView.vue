<template>
  <div class="page">
    <div class="toolbar">
      <router-link class="btn btn-sm" to="/my">返回</router-link>
      <h2 style="margin: 0">编辑 Agent · {{ name }}</h2>
      <span style="flex: 1"></span>
      <router-link class="btn btn-sm" :to="`/agents/${name}/chat`">打开会话调试</router-link>
      <button class="btn btn-primary btn-sm" type="button" :disabled="saving" @click="save">
        {{ saving ? '保存中…' : '保存配置' }}
      </button>
    </div>
    <div v-if="error" class="alert alert-error">{{ error }}</div>
    <div v-if="notice" class="alert alert-success">{{ notice }}</div>

    <div v-if="loading" class="panel skeleton" style="height: 160px"></div>
    <template v-else>
      <div class="panel">
        <h3>人格与提示词</h3>
        <div class="field"><label>描述</label><input v-model="form.description" class="input" /></div>
        <div class="field"><label>提示词</label><textarea v-model="form.prompt" class="textarea" rows="8"></textarea></div>
        <div class="field">
          <label>绑定能力（tool / mcp / skill / llm / builtin）</label>
          <div v-for="(dep, idx) in form.dependencies" :key="idx" class="dep-row">
            <select v-model="dep.type" class="select">
              <option value="tool">工具</option>
              <option value="mcp">连接器</option>
              <option value="skill">技能</option>
              <option value="builtin">内置编程工具</option>
            </select>
            <input v-model="dep.name" class="input" placeholder="能力名" />
            <input v-model="dep.version" class="input" placeholder="版本（可空）" />
            <button class="btn btn-sm" type="button" @click="form.dependencies.splice(idx, 1)">删除</button>
          </div>
          <button class="btn btn-sm" type="button" @click="form.dependencies.push({ type: 'tool', name: '', version: '' })">
            添加依赖
          </button>
        </div>
      </div>

      <div class="panel">
        <h3>模型与循环</h3>
        <div class="field-row">
          <div class="field">
            <label>LLM 模块（底层 Runtime 模块）</label>
            <select v-model="form.runtime.model.module" class="select">
              <option value="">平台默认 LLM</option>
              <option v-for="mod in llmCaps" :key="mod.id || mod.name" :value="mod.name">
                {{ mod.display_name || mod.name }}（{{ mod.name }}）
              </option>
            </select>
          </div>
          <div class="field">
            <label>温度</label>
            <input v-model.number="form.runtime.model.temperature" type="number" step="0.1" min="0" max="2" class="input" />
          </div>
        </div>
        <div class="field-row">
          <div class="field">
            <label>循环策略</label>
            <select v-model="form.runtime.loop.strategy" class="select">
              <option value="react">ReAct</option>
              <option value="reflective">Reflective</option>
              <option value="team">Team（TEAM.md）</option>
            </select>
          </div>
          <div class="field">
            <label>最大迭代轮数</label>
            <input v-model.number="form.runtime.loop.max_iterations" type="number" min="1" class="input" />
          </div>
          <div class="field">
            <label>评估前执行轮数</label>
            <input v-model.number="form.runtime.loop.max_execute_rounds_before_eval" type="number" min="1" class="input" />
          </div>
        </div>
        <div class="field">
          <label><input v-model="form.runtime.loop.plan_mode" type="checkbox" /> 先制定计划</label>
        </div>
      </div>

      <div class="panel">
        <h3>记忆与反思</h3>
        <div class="field-row">
          <div class="field">
            <label><input v-model="form.runtime.memory.enabled" type="checkbox" /> 启用长期记忆</label>
            <label><input v-model="form.runtime.memory.auto_extract" type="checkbox" /> 自动抽取记忆</label>
          </div>
          <div class="field">
            <label>记忆注入上限</label>
            <input v-model.number="form.runtime.memory.injection_limit" type="number" min="1" class="input" />
          </div>
          <div class="field">
            <label>每类上限</label>
            <input v-model.number="form.runtime.memory.per_category_limit" type="number" min="1" class="input" />
          </div>
        </div>
        <div class="field-row">
          <div class="field">
            <label><input v-model="form.runtime.reflection.enabled" type="checkbox" /> 启用任务反思</label>
            <label><input v-model="form.runtime.reflection.save_to_memory" type="checkbox" /> 反思写入记忆</label>
          </div>
          <div class="field">
            <label>最大反思轮数</label>
            <input v-model.number="form.runtime.reflection.max_rounds" type="number" min="1" class="input" />
          </div>
          <div class="field">
            <label>上下文预算（0=自动）</label>
            <input v-model.number="form.runtime.context.max_tokens" type="number" min="0" class="input" />
          </div>
        </div>
      </div>

      <div class="panel">
        <div class="section-head">
          <h3>记忆条目</h3>
          <button class="btn btn-sm" type="button" @click="loadMemories">刷新</button>
        </div>
        <p v-if="!memories.length" class="muted small">暂无记忆条目。</p>
        <div v-for="m in memories" :key="m.id" class="memory-row">
          <span class="badge">{{ m.category }}</span>
          <span class="badge">{{ m.scope }}</span>
          <span class="memory-content">{{ m.content }}</span>
          <button class="btn btn-sm" type="button" @click="removeMemory(m)">删除</button>
        </div>
      </div>

      <div class="panel">
        <div class="section-head">
          <h3>最近反思</h3>
          <button class="btn btn-sm" type="button" @click="loadReflections">刷新</button>
        </div>
        <p v-if="!reflections.length" class="muted small">暂无反思记录。</p>
        <div v-for="r in reflections" :key="r.id" class="reflection-row">
          <div><strong>{{ r.summary }}</strong> <span class="muted small">评分 {{ r.score }}</span></div>
          <ul v-if="r.lessons && r.lessons.length" class="small">
            <li v-for="(l, idx) in r.lessons" :key="idx">{{ typeof l === 'string' ? l : (l.knowledge || JSON.stringify(l)) }}</li>
          </ul>
          <div class="muted small">{{ r.created_at }}</div>
        </div>
      </div>
    </template>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from 'vue'
import { api, ApiError } from '../api'

const props = defineProps({ name: { type: String, required: true } })

const loading = ref(true)
const saving = ref(false)
const error = ref('')
const notice = ref('')
const llmCaps = ref([])
const memories = ref([])
const reflections = ref([])
const form = reactive({
  description: '',
  prompt: '',
  dependencies: [],
  runtime: {
    loop: { strategy: 'react', max_iterations: 10, plan_mode: false, max_execute_rounds_before_eval: 3 },
    model: { module: '', temperature: 0.3 },
    context: { max_tokens: 0, compress_ratio: 0.6, sliding_window_size: 10, summary_max_chars: 6000 },
    memory: { enabled: false, scope: 'agent_user', auto_extract: false, injection_limit: 24, per_category_limit: 5 },
    reflection: { enabled: false, trigger: 'on_finish', max_rounds: 1, save_to_memory: false }
  }
})

function mergeRuntime(raw) {
  const value = raw && typeof raw === 'object' ? raw : {}
  for (const [key, defaults] of Object.entries(form.runtime)) {
    if (defaults && typeof defaults === 'object' && !Array.isArray(defaults)) {
      form.runtime[key] = { ...defaults, ...(value[key] || {}) }
    } else if (value[key] !== undefined) {
      form.runtime[key] = value[key]
    }
  }
}

function describeError(err) {
  return err instanceof ApiError ? err.message : (err?.message || '请求失败')
}

async function load() {
  loading.value = true
  error.value = ''
  try {
    const data = await api.get(`/agents/${props.name}/edit`)
    form.description = data.description || data.capability?.description || ''
    form.prompt = data.prompt || ''
    form.dependencies = (data.dependencies || []).map((d) => ({ ...d }))
    mergeRuntime(data.runtime)
    llmCaps.value = await api.get('/runtime/llm-modules')
  } catch (err) {
    error.value = describeError(err)
  } finally {
    loading.value = false
  }
  await Promise.all([loadMemories(), loadReflections()])
}

async function loadMemories() {
  try {
    memories.value = await api.get(`/runtime/agents/${props.name}/memories?limit=100`)
  } catch {
    memories.value = []
  }
}

async function loadReflections() {
  try {
    reflections.value = await api.get(`/runtime/agents/${props.name}/reflections?limit=20`)
  } catch {
    reflections.value = []
  }
}

async function removeMemory(memory) {
  try {
    await api.delete(`/runtime/agents/${props.name}/memories/${memory.id}`)
    memories.value = memories.value.filter((m) => m.id !== memory.id)
  } catch (err) {
    error.value = describeError(err)
  }
}

async function save() {
  saving.value = true
  error.value = ''
  notice.value = ''
  try {
    const data = await api.put(`/agents/${props.name}/edit`, {
      prompt: form.prompt,
      description: form.description,
      dependencies: form.dependencies.filter((d) => d.name && d.type),
      runtime: form.runtime
    })
    mergeRuntime(data.runtime)
    notice.value = '已保存为草稿/新版本。'
  } catch (err) {
    error.value = describeError(err)
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>

<style scoped>
.toolbar { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; flex-wrap: wrap; }
.field-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; }
.dep-row { display: grid; grid-template-columns: 120px 1fr 120px auto; gap: 8px; margin-bottom: 8px; }
.section-head { display: flex; align-items: center; justify-content: space-between; }
.memory-row { display: flex; align-items: center; gap: 8px; padding: 8px 0; border-bottom: 1px dashed var(--border); }
.memory-content { flex: 1; word-break: break-word; }
.reflection-row { padding: 8px 0; border-bottom: 1px dashed var(--border); }
.small { font-size: 12px; }
@media (max-width: 720px) { .dep-row { grid-template-columns: 1fr; } }
</style>
