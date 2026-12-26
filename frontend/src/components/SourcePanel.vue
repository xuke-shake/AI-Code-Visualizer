<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import type { DiagramNodeSource } from '@/types'

const props = defineProps<{
  selectedLabel: string
  source: DiagramNodeSource | null
  edited?: boolean
}>()

const evidenceLabels = {
  notice: '提示或日志，仅供参考',
  declaration: '默认声明，仅供参考',
  precondition: '执行前提，并非最终判断',
  secondary_check: '局部检查，是否适用需核对',
  condition: '分支判断',
}
const locationIndex = ref(0)
const locations = computed(() => props.source?.sourceLocations ?? [])
const activeSource = computed(() => locations.value[locationIndex.value] ?? props.source)
watch([() => props.source, () => props.selectedLabel], () => { locationIndex.value = 0 })

const lines = computed(() => {
  const source = activeSource.value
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
const displayVersion = computed(() => activeSource.value?.codeVersion || activeSource.value?.fileHash || '')
const isEditUnconfirmed = computed(() => Boolean(props.edited && props.selectedLabel && (!props.source || props.source.unresolved)))
</script>

<template>
  <section class="page-card source-panel" :class="{ 'multiple-locations': locations.length > 1 }">
    <div class="app-panel-title">
      <div>
        <h3 class="section-title">源码</h3>
        <p class="muted">{{ selectedLabel ? `对象：${selectedLabel}` : '点击图表对象查看源码' }}</p>
      </div>
    </div>

    <div v-if="activeSource || isEditUnconfirmed" class="source-meta">
      <template v-if="locations.length > 1">
        <strong class="location-count" aria-live="polite">源码位置 {{ locationIndex + 1 }} / {{ locations.length }}</strong>
        <div :key="source?.nodeId" class="location-options" role="group" aria-label="选择源码位置">
          <button
            v-for="(location, index) in locations" :key="index" type="button"
            :aria-pressed="index === locationIndex" :title="location.filePath + ':' + location.referenceLine"
            @click="locationIndex = index"
          >
            <span class="location-number">{{ index + 1 }}</span>
            <span>
              <strong v-if="location.locationLabel">{{ location.locationLabel }}</strong>
              <span>{{ location.filePath?.split('/').pop() }}:{{ location.referenceLine }}</span>
            </span>
          </button>
        </div>
      </template>
      <span v-if="activeSource?.nodeId" class="badge">标识：{{ activeSource.nodeId }}</span>
      <span v-if="displayVersion" class="badge">版本：{{ displayVersion }}</span>
      <span v-if="activeSource?.filePath" class="badge">{{ activeSource.filePath }}</span>
      <span v-if="activeSource?.startLine != null && activeSource?.endLine != null" class="badge">第 {{ activeSource.startLine }} - {{ activeSource.endLine }} 行</span>
      <span v-if="isEditUnconfirmed" class="badge warning">编辑后未确认</span>
      <span v-else-if="activeSource?.unresolved" class="badge warning">未确认</span>
      <span v-else-if="activeSource?.referenceKind === 'branch_guard' && lines.length" class="badge">
        根据分支推断第 {{ activeSource.referenceLine }} 行判断
      </span>
      <span v-else-if="activeSource?.referenceKind === 'retained_default' && activeSource.guardLine && lines.length" class="badge">
        第 {{ activeSource.guardLine }} 行条件不成立，沿用第 {{ activeSource.referenceLine }} 行的默认值
      </span>
      <span v-else-if="activeSource?.referenceLine && lines.length" class="badge" title="已核对源码原文，业务含义仍需确认">
        {{ activeSource.referenceKind === 'reviewed' ? '已复核' : '模型引用' }}第 {{ activeSource.referenceLine }} 行
      </span>
      <span v-if="activeSource?.alsoCited && lines.length" class="badge">模型也直接引用此行</span>
      <span v-if="activeSource?.evidenceRole && lines.length" class="badge">{{ evidenceLabels[activeSource.evidenceRole] }}</span>
    </div>

    <div v-if="lines.length" :key="(activeSource?.nodeId ?? selectedLabel) + ':' + locationIndex" class="code-block">
      <template v-for="(line, index) in lines" :key="index">
        <div v-if="line.gap" class="code-line muted"><span>…</span><span>{{ line.text }}</span></div>
        <div v-else class="code-line" :class="{ 'model-reference': line.number === activeSource?.referenceLine }">
          <span>{{ line.number }}</span><code>{{ line.text }}</code>
        </div>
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
  grid-template-columns: minmax(0, 1fr);
  grid-template-rows: auto auto minmax(0, 1fr);
  gap: 4px;
  height: 100%;
  background: var(--bg-sidebar);
}

.source-panel p {
  margin: 1px 0 0;
  overflow-wrap: anywhere;
  font-size: 10px;
}

.multiple-locations {
  grid-template-rows: auto auto minmax(100px, 1fr);
  overflow: auto;
}

.source-meta {
  overflow-wrap: anywhere;
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
}

.location-count {
  font-size: 11px;
}

.location-options {
  width: 100%;
  display: grid;
  gap: 3px;
  max-height: min(150px, 24vh);
  overflow: auto;
}

.location-options button {
  display: grid;
  grid-template-columns: 18px minmax(0, 1fr);
  align-items: center;
  gap: 5px;
  padding: 4px;
  text-align: left;
  color: var(--text);
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  font-size: 11px;
}

.location-options button:hover {
  background: var(--btn-secondary-hover);
}

.location-options button[aria-pressed="true"] {
  border-color: var(--primary);
  background: #e3efff;
}

.location-options strong {
  display: block;
}

.location-number {
  text-align: center;
  font-weight: 600;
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

.model-reference {
  background: #e3efff;
  box-shadow: inset 3px 0 var(--primary);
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
