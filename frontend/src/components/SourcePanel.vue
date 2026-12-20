<script setup lang="ts">
import { computed } from 'vue'
import type { DiagramNodeSource } from '@/types'

const props = defineProps<{
  selectedLabel: string
  source: DiagramNodeSource | null
  edited?: boolean
}>()

const lines = computed(() => {
  const source = props.source
  if (!source || source.unresolved || source.startLine == null || source.endLine == null) return []
  const text = source.code.split('\n')
  const ranges = source.lineRanges ?? [[source.startLine, source.endLine]]
  const count = ranges.reduce((sum, [start, end]) => sum + end - start + 1, 0)
  if (count !== text.length) return []
  let offset = 0
  const rows: { number: number; text: string; gap: boolean }[] = []
  for (const [start, end] of ranges) {
    if (offset) rows.push({ number: start - 1, text: '中间行未包含在索引片段中', gap: true })
    for (let number = start; number <= end; number += 1) {
      rows.push({ number, text: text[offset++], gap: false })
    }
  }
  return rows
})
const displayVersion = computed(() => props.source?.codeVersion || props.source?.fileHash || '')
const isEditUnconfirmed = computed(() => Boolean(props.edited && props.selectedLabel && (!props.source || props.source.unresolved)))
</script>

<template>
  <section class="page-card source-panel">
    <div class="app-panel-title">
      <div>
        <h3 class="section-title">源码</h3>
        <p class="muted">{{ selectedLabel ? `对象：${selectedLabel}` : '点击图表对象查看源码' }}</p>
      </div>
    </div>

    <div v-if="source || isEditUnconfirmed" class="source-meta">
      <span v-if="source?.nodeId" class="badge">标识：{{ source.nodeId }}</span>
      <span v-if="displayVersion" class="badge">版本：{{ displayVersion }}</span>
      <span v-if="source?.filePath" class="badge">{{ source.filePath }}</span>
      <span v-if="source?.startLine != null && source?.endLine != null" class="badge">第 {{ source.startLine }} - {{ source.endLine }} 行</span>
      <span v-if="isEditUnconfirmed" class="badge warning">编辑后未确认</span>
      <span v-else-if="source?.unresolved" class="badge warning">未确认</span>
    </div>

    <div v-if="lines.length" class="code-block">
      <template v-for="(line, index) in lines" :key="index">
        <div v-if="line.gap" class="code-line muted"><span>…</span><span>{{ line.text }}</span></div>
        <div v-else class="code-line"><span>{{ line.number }}</span><code>{{ line.text }}</code></div>
      </template>
    </div>

    <div v-else-if="isEditUnconfirmed" class="empty-hint">
      图表已被手动编辑，当前无法确认“{{ selectedLabel }}”与源码的对应关系，请重新生成图表以恢复定位。
    </div>
    <div v-else-if="source?.unresolved" class="empty-hint">{{ source.reason || '该对象暂无可靠源码定位信息' }}</div>
    <div v-else-if="selectedLabel" class="empty-hint">当前对象“{{ selectedLabel }}”无源码依据，无法定位到具体代码位置。</div>
    <div v-else class="empty-hint">点击图表中的节点或对象查看对应源码位置</div>
  </section>
</template>

<style scoped>
.source-panel {
  padding: 6px;
  display: grid;
  grid-template-rows: auto auto minmax(0, 1fr);
  gap: 4px;
  height: 100%;
  background: var(--bg-sidebar);
}

.source-panel p {
  margin: 1px 0 0;
  font-size: 10px;
}

.source-meta {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.code-block {
  min-height: 0;
  overflow: auto;
  border-radius: var(--radius-sm);
  background: var(--bg-sidebar);
  border: 1px solid rgba(255, 255, 255, 0.04);
}

.code-line {
  display: grid;
  grid-template-columns: 32px 1fr;
  gap: 6px;
  padding: 4px 6px;
  border-bottom: 1px solid rgba(255, 255, 255, 0.03);
  font-size: 11px;
}

.code-line span {
  color: var(--muted);
}

code {
  white-space: pre-wrap;
  word-break: break-word;
  font-family: Consolas, 'Courier New', monospace;
}

.empty-hint {
  display: grid;
  place-items: center;
  min-height: 100px;
  border-radius: var(--radius-sm);
  border: 1px dashed rgba(255, 255, 255, 0.08);
  color: var(--muted);
  font-size: 11px;
}

.warning {
  color: #f3c48b;
}
</style>
