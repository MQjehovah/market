<script setup>
import { computed } from 'vue'
import { renderMarkdown } from '../utils/markdown'

const props = defineProps({
  content: { type: String, default: '' }
})

const html = computed(() => renderMarkdown(props.content))
</script>

<template>
  <div class="md-body" v-html="html"></div>
</template>

<style scoped>
.md-body {
  min-width: 0;
  color: inherit;
  font-size: 14px;
  line-height: 1.68;
  overflow-wrap: anywhere;
  word-break: break-word;
}
.md-body :deep(h1),
.md-body :deep(h2),
.md-body :deep(h3),
.md-body :deep(h4),
.md-body :deep(h5),
.md-body :deep(h6) {
  margin: 0.9em 0 0.45em;
  line-height: 1.35;
  font-weight: 650;
  color: inherit;
}
.md-body :deep(h1) { font-size: 1.35em; }
.md-body :deep(h2) { font-size: 1.22em; }
.md-body :deep(h3) { font-size: 1.1em; }
.md-body :deep(h4) { font-size: 1em; }
.md-body :deep(p) { margin: 0.55em 0; }
.md-body :deep(ul),
.md-body :deep(ol) { margin: 0.55em 0; padding-left: 1.4em; }
.md-body :deep(li) { margin: 0.22em 0; }
.md-body :deep(li > p) { margin: 0.25em 0; }
.md-body :deep(blockquote) {
  margin: 0.7em 0;
  padding: 6px 12px;
  border-left: 3px solid var(--border-strong);
  border-radius: 0 6px 6px 0;
  background: var(--panel-2);
  color: var(--muted);
}
.md-body :deep(a) {
  color: var(--primary);
  text-decoration: underline;
  text-underline-offset: 2px;
}
.md-body :deep(hr) {
  margin: 1em 0;
  border: 0;
  border-top: 1px solid var(--border);
}
.md-body :deep(pre) {
  margin: 0.75em 0;
  padding: 12px 14px;
  max-width: 100%;
  overflow-x: auto;
  border-radius: 10px;
  background: #0f172a;
  color: #e2e8f0;
  font-size: 12px;
  line-height: 1.55;
}
.md-body :deep(code) {
  font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  font-size: 0.92em;
}
.md-body :deep(:not(pre) > code) {
  padding: 1px 6px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--panel-2);
  color: #2451c7;
}
.md-body :deep(pre code) {
  padding: 0;
  border: 0;
  background: transparent;
  color: inherit;
  font-size: inherit;
}
.md-body :deep(.md-table-wrap) {
  width: 100%;
  max-width: 100%;
  margin: 0.75em 0;
  overflow-x: auto;
}
.md-body :deep(table) {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
.md-body :deep(th),
.md-body :deep(td) {
  padding: 7px 10px;
  border: 1px solid var(--border);
  text-align: left;
  vertical-align: top;
  word-break: break-word;
}
.md-body :deep(th) {
  background: var(--panel-2);
  color: var(--muted);
  font-weight: 600;
  white-space: nowrap;
}
.md-body :deep(img) {
  max-width: 100%;
  height: auto;
  border-radius: 6px;
}
.md-body :deep(del) { opacity: 0.7; }
</style>
