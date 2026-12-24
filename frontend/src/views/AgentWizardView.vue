<template>
  <div class="page">
    <div class="toolbar">
      <router-link class="btn btn-sm" to="/">返回</router-link>
      <h2 style="margin: 0">创建 Agent</h2>
      <span class="muted small">声明式配置人格、工具、模型、循环、记忆与反思；默认私有草稿可直接试聊。</span>
    </div>

    <div class="wizard-steps">
      <button
        v-for="(label, idx) in stepLabels"
        :key="label"
        type="button"
        class="step-pill"
        :class="{ active: step === idx + 1, done: step > idx + 1 }"
        @click="goStep(idx + 1)"
      >
        {{ idx + 1 }}. {{ label }}
      </button>
    </div>

    <div v-if="error" class="alert alert-error">{{ error }}</div>
    <div v-if="notice" class="alert alert-success">{{ notice }}</div>

    <div class="panel wizard-panel">
      <!-- Step 1: persona -->
      <template v-if="step === 1">
        <h3>人格与模板</h3>
        <div class="field">
          <label>模板</label>
          <select v-model="form.template" class="select" @change="applyTemplate">
            <option value="general">通用助手</option>
            <option value="coding">编程 Agent</option>
            <option value="zero-employee">零号员工</option>
          </select>
          <p class="muted small">选择模板会填充默认提示词与运行时配置，可继续修改。</p>
        </div>
        <div class="field-row">
          <div class="field">
            <label>逻辑名称（唯一）</label>
            <input v-model="form.name" class="input" placeholder="例如 my-assistant" />
          </div>
          <div class="field">
            <label>显示名称</label>
            <input v-model="form.displayName" class="input" placeholder="例如 我的助手" />
          </div>
        </div>
        <div class="field">
          <label>描述</label>
          <input v-model="form.description" class="input" placeholder="一句话说明这个 Agent 负责什么" />
        </div>
        <div class="field">
          <label>提示词 / 人格</label>
          <textarea v-model="form.prompt" class="textarea" rows="8"></textarea>
        </div>
      </template>

      <!-- Step 2: tools -->
      <template v-else-if="step === 2">
        <h3>工具集与依赖</h3>
        <p class="muted small">选择已发布能力（工具/连接器/技能/LLM），或保留编程模板的内置工具。</p>
        <div v-if="templatesDeps" class="muted small">当前模板自带内置编程工具；不额外选择时会自动绑定。</div>
        <div class="dep-grid">
          <label v-for="cap in selectableCaps" :key="cap.id || (cap.name + cap.type)" class="dep-card">
            <input type="checkbox" :checked="hasDep(cap)" @change="toggleDep(cap, $event.target.checked)" />
            <span class="badge">{{ typeLabels[cap.type] || cap.type }}</span>
            <span>{{ cap.display_name || cap.name }}</span>
            <span class="muted small">{{ cap.name }} v{{ cap.version }}</span>
          </label>
        </div>
        <p v-if="!selectableCaps.length" class="muted small">暂无可选能力，可直接下一步。</p>
      </template>

      <!-- Step 3: model/loop -->
      <template v-else-if="step === 3">
        <h3>模型与循环</h3>
        <div class="field-row">
          <div class="field">
            <label>LLM 模块（底层 Runtime 模块）</label>
            <select v-model="form.runtime.model.module" class="select">
              <option value="">平台默认 LLM</option>
              <option v-for="mod in llmModules" :key="mod.id || mod.name" :value="mod.name">
                {{ mod.display_name || mod.name }}（{{ mod.name }}）
              </option>
            </select>
            <p class="muted small">LLM 模块由管理员在治理后台维护，类似 loop/context 底层模块，不是 tool/mcp 能力。</p>
          </div>
          <div class="field">
            <label>温度</label>
            <input v-model.number="form.runtime.model.temperature" type="number" step="0.1" min="0" max="2" class="input" />
          </div>
          <div class="field">
            <label>最大迭代轮数</label>
            <input v-model.number="form.runtime.loop.max_iterations" type="number" min="1" class="input" />
          </div>
        </div>
        <div class="field-row">
          <div class="field">
            <label>循环策略</label>
            <select v-model="form.runtime.loop.strategy" class="select">
              <option value="react">ReAct</option>
              <option value="reflective">Reflective（计划/执行/评估）</option>
              <option value="team">Team（TEAM.md 流水线）</option>
            </select>
          </div>
          <div class="field">
            <label>评估前执行轮数</label>
            <input v-model.number="form.runtime.loop.max_execute_rounds_before_eval" type="number" min="1" class="input" />
          </div>
          <div class="field">
            <label>上下文窗口（0=自动）</label>
            <input v-model.number="form.runtime.context.max_tokens" type="number" min="0" class="input" />
          </div>
        </div>
        <div class="field">
          <label><input v-model="form.runtime.loop.plan_mode" type="checkbox" /> 先制定计划再执行</label>
        </div>
      </template>

      <!-- Step 4: memory/reflection -->
      <template v-else-if="step === 4">
        <h3>记忆与反思</h3>
        <div class="field-row">
          <div class="field">
            <label><input v-model="form.runtime.memory.enabled" type="checkbox" /> 启用长期记忆</label>
            <label><input v-model="form.runtime.memory.auto_extract" type="checkbox" /> 自动抽取记忆</label>
          </div>
          <div class="field">
            <label>注入上限</label>
            <input v-model.number="form.runtime.memory.injection_limit" type="number" min="1" class="input" />
          </div>
          <div class="field">
            <label>每类上限</label>
            <input v-model.number="form.runtime.memory.per_category_limit" type="number" min="1" class="input" />
          </div>
        </div>
        <div class="field-row">
          <div class="field">
            <label><input v-model="form.runtime.reflection.enabled" type="checkbox" /> 启用任务结束反思</label>
            <label><input v-model="form.runtime.reflection.save_to_memory" type="checkbox" /> 反思写入长期记忆</label>
          </div>
          <div class="field">
            <label>最大反思轮数</label>
            <input v-model.number="form.runtime.reflection.max_rounds" type="number" min="1" class="input" />
          </div>
          <div class="field">
            <label>滑动窗口大小</label>
            <input v-model.number="form.runtime.context.sliding_window_size" type="number" min="1" class="input" />
          </div>
        </div>
      </template>

      <!-- Step 5: save + trial -->
      <template v-else>
        <div v-if="!created">
          <h3>确认并保存草稿</h3>
          <p><strong>{{ form.displayName || form.name }}</strong>（{{ form.name }}）</p>
          <ul class="summary-list">
            <li>模板：{{ form.template }}</li>
            <li>循环：{{ form.runtime.loop.strategy }} / 最大 {{ form.runtime.loop.max_iterations }} 轮</li>
            <li>LLM 模块：{{ form.runtime.model.module || '平台默认' }}</li>
            <li>记忆：{{ form.runtime.memory.enabled ? '开启' : '关闭' }}；反思：{{ form.runtime.reflection.enabled ? '开启' : '关闭' }}</li>
            <li>依赖：{{ form.dependencies.length ? form.dependencies.map((d) => `${d.type}:${d.name}`).join('、') : '模板默认' }}</li>
          </ul>
          <button class="btn btn-primary" type="button" :disabled="saving" @click="save">
            {{ saving ? '保存中…' : '保存为私有草稿并试聊' }}
          </button>
        </div>
        <div v-else>
          <h3>已创建：{{ created.name }}</h3>
          <p class="muted small">
            草稿默认私有，仅自己可用；公开上架请到详情页提交审核。
            <router-link :to="`/agents/${created.name}/edit`">编辑配置</router-link>
            ·
            <router-link :to="`/capabilities/${created.id}`">查看详情</router-link>
          </p>
          <ZeroEmployeeChat
            :agent-name="created.name"
            :title="form.displayName || created.name"
            subtitle="草稿试聊：直接验证提示词、工具、模型与上下文效果。"
            :show-debug="true"
          />
        </div>
      </template>

      <div v-if="step < 5 && !created" class="wizard-foot">
        <button class="btn" type="button" :disabled="step === 1" @click="goStep(step - 1)">上一步</button>
        <button class="btn btn-primary" type="button" @click="goStep(step + 1)">下一步</button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, reactive, ref } from 'vue'
import { api, ApiError } from '../api'
import ZeroEmployeeChat from '../components/ZeroEmployeeChat.vue'
import { TYPE_LABELS } from '../utils/format'

const stepLabels = ['人格与模板', '工具集', '模型与循环', '记忆与反思', '保存与试聊']
const step = ref(1)
const saving = ref(false)
const error = ref('')
const notice = ref('')
const created = ref(null)
const allCaps = ref([])
const typeLabels = TYPE_LABELS

const TEMPLATE_PROMPTS = {
  general: '你是一名高效、可靠的 AI 助手。先理解用户目标，必要时使用绑定工具获取真实信息，不要编造数据；回答简洁、结构清晰。',
  coding: '你是代码工程师。先澄清需求与约束，再制定简要计划；优先阅读代码，小步修改并运行测试/诊断验证，最后说明变更与验证结果。',
  'zero-employee': '你是公司的零号员工（Rosiwit AI 工作助手），帮助员工基于日程、云盘、会议与协作工具完成日常工作；不编造数据，遵守工具审批与策略。'
}

function defaultRuntime() {
  return {
    loop: { strategy: 'react', max_iterations: 10, plan_mode: false, max_execute_rounds_before_eval: 3, max_team_loops: 2 },
    model: { module: '', temperature: 0.3 },
    context: { max_tokens: 0, compress_ratio: 0.6, sliding_window_size: 10, summary_max_chars: 6000 },
    memory: { enabled: true, scope: 'agent_user', auto_extract: true, injection_limit: 24, per_category_limit: 5 },
    reflection: { enabled: true, trigger: 'on_finish', max_rounds: 1, save_to_memory: true }
  }
}

const form = reactive({
  template: 'general',
  name: '',
  displayName: '',
  description: '',
  prompt: TEMPLATE_PROMPTS.general,
  dependencies: [],
  runtime: defaultRuntime(),
  visibility: 'private'
})

const llmModules = ref([])
const selectableCaps = computed(() => allCaps.value.filter((c) => ['tool', 'mcp', 'skill'].includes(c.type)))
const templatesDeps = computed(() => form.template === 'coding' && form.dependencies.length === 0)

function describeError(err) {
  return err instanceof ApiError ? err.message : (err?.message || '请求失败')
}

function replaceRuntime(next) {
  const base = defaultRuntime()
  for (const key of Object.keys(base)) {
    form.runtime[key] = { ...base[key], ...((next && next[key]) || {}) }
  }
}

function applyTemplate() {
  form.prompt = TEMPLATE_PROMPTS[form.template] || form.prompt
  if (form.template === 'coding') {
    const runtime = defaultRuntime()
    runtime.loop.strategy = 'reflective'
    runtime.loop.max_iterations = 20
    runtime.loop.plan_mode = true
    runtime.context.sliding_window_size = 12
    replaceRuntime(runtime)
    form.dependencies = []
  } else if (form.template === 'zero-employee') {
    const runtime = defaultRuntime()
    runtime.loop.max_iterations = 12
    replaceRuntime(runtime)
  } else {
    replaceRuntime(defaultRuntime())
  }
}

function hasDep(cap) {
  return form.dependencies.some((d) => d.name === cap.name && d.type === cap.type)
}

function toggleDep(cap, checked) {
  if (checked) {
    if (!hasDep(cap)) {
      form.dependencies.push({ name: cap.name, type: cap.type, version: cap.version || '' })
    }
  } else {
    form.dependencies = form.dependencies.filter((d) => !(d.name === cap.name && d.type === cap.type))
  }
}

function goStep(target) {
  error.value = ''
  if (target === 5 && !form.name.trim()) {
    error.value = '请先填写逻辑名称'
    step.value = 1
    return
  }
  if (target >= 2 && !form.prompt.trim()) {
    error.value = '请先填写提示词/人格'
    step.value = 1
    return
  }
  step.value = Math.max(1, Math.min(5, target))
}

async function save() {
  saving.value = true
  error.value = ''
  notice.value = ''
  try {
    const payload = {
      name: form.name.trim(),
      display_name: form.displayName.trim() || form.name.trim(),
      description: form.description.trim(),
      prompt: form.prompt.trim(),
      template: form.template,
      dependencies: form.dependencies.filter((d) => d.name),
      runtime: form.runtime,
      visibility: 'private'
    }
    created.value = await api.post('/agents/wizard', payload)
    notice.value = `已创建私有草稿：${created.value.name}`
  } catch (err) {
    error.value = describeError(err)
  } finally {
    saving.value = false
  }
}

onMounted(async () => {
  try {
    llmModules.value = await api.get('/runtime/llm-modules')
  } catch {
    llmModules.value = []
  }
  const merged = new Map()
  for (const type of ['tool', 'mcp', 'skill']) {
    try {
      const resp = await api.get(`/capabilities?type=${type}&page_size=100`)
      for (const item of resp.items || []) {
        merged.set(`${item.type}:${item.name}`, item)
      }
    } catch {
      // 单一类型加载失败不阻断向导
    }
  }
  allCaps.value = [...merged.values()]
})
</script>

<style scoped>
.toolbar { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; flex-wrap: wrap; }
.wizard-steps { display: flex; gap: 8px; flex-wrap: wrap; margin-bottom: 12px; }
.step-pill { border: 1px solid var(--border); background: var(--panel, #fff); color: inherit; border-radius: 999px; padding: 6px 12px; cursor: pointer; font-size: 12px; }
.step-pill.active { border-color: var(--primary); color: var(--primary); font-weight: 600; }
.step-pill.done { background: var(--primary-soft, #eef2ff); }
.wizard-panel { padding: 18px; }
.wizard-foot { display: flex; justify-content: flex-end; gap: 8px; margin-top: 16px; }
.field-row { display: grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap: 12px; }
.dep-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr)); gap: 8px; max-height: 320px; overflow: auto; }
.dep-card { display: flex; align-items: center; gap: 8px; padding: 8px 10px; border: 1px solid var(--border); border-radius: 8px; cursor: pointer; }
.summary-list { line-height: 1.9; }
.small { font-size: 12px; }
</style>
