<template>
  <div class="page">
    <div class="toolbar">
      <router-link class="btn btn-sm" to="/my">返回我的能力</router-link>
      <h2 style="margin: 0">Agent 会话调试 · {{ name }}</h2>
      <span style="flex: 1"></span>
      <router-link v-if="authState.token" class="btn btn-sm" :to="`/agents/${name}/edit`">编辑配置</router-link>
    </div>
    <ZeroEmployeeChat
      :agent-name="name"
      :title="name"
      subtitle="通用 Agent 会话：支持工具轨迹、上下文统计、权限审批与团队/反思阶段展示。"
      :show-debug="true"
    />
  </div>
</template>

<script setup>
import { authState } from '../stores/auth'
import ZeroEmployeeChat from '../components/ZeroEmployeeChat.vue'

defineProps({ name: { type: String, required: true } })
</script>

<style scoped>
.toolbar { display: flex; align-items: center; gap: 10px; margin-bottom: 12px; flex-wrap: wrap; }
</style>
