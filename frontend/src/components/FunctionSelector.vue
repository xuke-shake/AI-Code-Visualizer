<script setup lang="ts">
import { computed } from 'vue'
import { useAnalysisStore } from '@/stores/analysisStore'

const analysisStore = useAnalysisStore()

// v-model 双向绑定到 store 的 selectedFunctionId
const selectedId = computed({
  get: () => analysisStore.selectedFunctionId ?? '',
  set: (value: string) => analysisStore.selectFunction(value),
})
</script>

<template>
  <select
    v-model="selectedId"
    class="function-selector"
    :disabled="analysisStore.functions.length === 0"
    :title="analysisStore.loading ? '函数列表加载中…' : '选择要分析的函数'"
  >
    <option value="" disabled>
      {{ analysisStore.loading ? '加载中…' : '选择函数' }}
    </option>
    <option v-for="fn in analysisStore.functions" :key="fn.id" :value="fn.id">
      {{ fn.name }} — {{ fn.filePath }}
    </option>
  </select>
</template>

<style scoped>

.function-selector {
  max-width: 175px;   /* ← 宽度上限 */
  padding: 4px 8px;   /* ← 内边距（字和边框的距离） */
  font-size: 12px;    /* ← 字号 */
  height: 28px;       /* ← 高度 */
  border-radius: 3px; /* ← 圆角 */
  border: 1px solid var(--border);
  background: var(--bg-elevated);
  color: var(--text-primary);
}

</style>
