<script setup lang="ts">
import CodeBlock from '@/components/CodeBlock.vue'
import type { DiagramNodeSource } from '@/types'

defineProps<{
  selectedLabel: string
  source: DiagramNodeSource | null
}>()
</script>

<template>
  <section class="page-card source-panel">
    <div class="app-panel-title">
      <div>
        <h3 class="section-title">源码</h3>
        <p class="muted">{{ selectedLabel ? `节点：${selectedLabel}` : '点击图表节点查看源码' }}</p>
      </div>
    </div>

    <div v-if="source && source.unresolved" class="empty-hint">
      {{ source.reason || '该节点暂无可靠源码定位信息' }}
    </div>
    <div v-else-if="source" class="source-code">
      <CodeBlock
        :file-path="source.filePath ?? ''"
        :start-line="source.startLine"
        :end-line="source.endLine"
        :code="source.code"
      />
    </div>
    <div v-else class="empty-hint">暂无源码定位信息</div>
  </section>
</template>

<style scoped>
.source-panel {
  padding: 6px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  height: 100%;
  background: var(--bg-sidebar);
}

.source-panel p {
  margin: 1px 0 0;
  font-size: 10px;
}

.source-code {
  flex: 1;
  min-height: 0;
}

.empty-hint {
  flex: 1;
  min-height: 100px;
  display: grid;
  place-items: center;
  border-radius: var(--radius-sm);
  border: 1px dashed rgba(255, 255, 255, 0.08);
  color: var(--text-muted);
  font-size: 11px;
}
</style>
