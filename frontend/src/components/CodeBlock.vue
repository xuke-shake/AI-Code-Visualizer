<script setup lang="ts">
import { computed } from 'vue'

const props = defineProps<{
  filePath?: string
  startLine?: number | null
  endLine?: number | null
  code: string
}>()

const lines = computed(() => props.code.split('\n'))
</script>

<template>
  <div class="code-block">
    <div v-if="filePath || (startLine != null && endLine != null)" class="code-block-meta">
      <span v-if="filePath" class="badge">{{ filePath }}</span>
      <span v-if="startLine != null && endLine != null" class="badge">{{ startLine }} - {{ endLine }}</span>
    </div>
    <div class="code-lines">
      <div v-for="(line, index) in lines" :key="`${index}-${line}`" class="code-line">
        <span class="code-line-number">{{ (startLine ?? 1) + index }}</span>
        <code>{{ line }}</code>
      </div>
    </div>
  </div>
</template>

<style scoped>
.code-block {
  display: flex;
  flex-direction: column;
  height: 100%;
  min-height: 0;
  border-radius: var(--radius-sm);
  background: var(--panel);
  border: 1px solid var(--border);
}

.code-block-meta {
  flex-shrink: 0;
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  padding: 6px;
  border-bottom: 1px solid var(--border);
}

.code-lines {
  flex: 1;
  min-height: 0;
  overflow: auto;
}

.code-line {
  display: grid;
  grid-template-columns: 32px 1fr;
  gap: 6px;
  padding: 4px 6px;
  font-size: 11px;
}

.code-line-number {
  color: var(--text-muted);
  text-align: right;
  user-select: none;
}

.code-line code {
  white-space: pre-wrap;
  word-break: break-word;
  font-family: Consolas, 'Courier New', monospace;
}
</style>
