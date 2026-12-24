<template>
  <div>
    <div v-if="error" class="alert alert-error">{{ error }}</div>
    <div v-if="notice" class="alert alert-success">{{ notice }}</div>
    <div class="panel">
      <div class="panel-head">
        <div>
          <h3 style="margin: 0">全局记忆提案</h3>
          <p class="muted small" style="margin: 4px 0 0">
            由 MemoryCurator 从用户私有记忆提炼的候选通用知识；审批通过后写入对应 Agent 的 global 记忆。
          </p>
        </div>
        <button class="btn btn-sm" type="button" @click="load">刷新</button>
      </div>
      <div v-if="!pending.length" class="muted small">暂无待审批提案。</div>
      <div v-for="p in pending" :key="p.id" class="proposal-row">
        <div class="proposal-main">
          <div>
            <span class="badge">{{ p.agent_name }}</span>
            <span class="badge">{{ p.category }}</span>
            <span class="muted small">{{ p.created_at }}</span>
          </div>
          <div class="proposal-content">{{ p.content }}</div>
        </div>
        <div class="proposal-actions">
          <button class="btn btn-sm" type="button" :disabled="busyId === p.id" @click="decide(p, false)">拒绝</button>
          <button class="btn btn-primary btn-sm" type="button" :disabled="busyId === p.id" @click="decide(p, true)">通过</button>
        </div>
      </div>
    </div>
    <div class="panel">
      <h3>已处理</h3>
      <div v-for="p in handled" :key="p.id" class="proposal-row">
        <div class="proposal-main">
          <div>
            <span class="badge">{{ p.agent_name }}</span>
            <span class="badge" :class="p.status === 'approved' ? 'badge-ok' : 'badge-muted'">{{ p.status }}</span>
            <span class="muted small">{{ p.decided_at }}</span>
          </div>
          <div class="proposal-content">{{ p.content }}</div>
        </div>
      </div>
      <p v-if="!handled.length" class="muted small">暂无处理记录。</p>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { api, ApiError } from '../api'

const pending = ref([])
const handled = ref([])
const error = ref('')
const notice = ref('')
const busyId = ref('')

function describeError(err) {
  return err instanceof ApiError ? err.message : (err?.message || '请求失败')
}

async function load() {
  error.value = ''
  try {
    const [p, all] = await Promise.all([
      api.get('/admin/memory-proposals?status=pending&limit=100'),
      api.get('/admin/memory-proposals?status=all&limit=100')
    ])
    pending.value = p || []
    handled.value = (all || []).filter((row) => row.status !== 'pending').slice(0, 50)
  } catch (err) {
    error.value = describeError(err)
  }
}

async function decide(row, approved) {
  busyId.value = row.id
  error.value = ''
  notice.value = ''
  try {
    await api.post(`/admin/memory-proposals/${row.id}/${approved ? 'approve' : 'reject'}`)
    notice.value = approved ? '已通过，写入 global 记忆' : '已拒绝该提案'
    await load()
  } catch (err) {
    error.value = describeError(err)
  } finally {
    busyId.value = ''
  }
}

onMounted(load)
</script>

<style scoped>
.panel-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; margin-bottom: 10px; }
.proposal-row { display: flex; justify-content: space-between; gap: 12px; align-items: flex-start; padding: 10px 0; border-bottom: 1px dashed var(--border); }
.proposal-main { flex: 1; }
.proposal-content { margin-top: 6px; white-space: pre-wrap; word-break: break-word; }
.proposal-actions { display: flex; gap: 8px; flex-shrink: 0; }
.small { font-size: 12px; }
</style>
