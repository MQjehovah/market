<template>
  <main class="zero-employee-page">
    <header class="page-head">
      <div>
        <h1>零号员工</h1>
      </div>
    </header>
    <ZeroEmployeeChat title="零号员工" :show-debug="true" />
  </main>
</template>

<script setup>
import ZeroEmployeeChat from '../components/ZeroEmployeeChat.vue'
</script>

<style scoped>
.zero-employee-page { max-width: 1120px; margin: 0 auto; padding: 24px 20px 40px; }
.page-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 16px; }
.page-head h1 { margin: 0 0 4px; font-size: 22px; }
.small { font-size: 12px; }
</style>
