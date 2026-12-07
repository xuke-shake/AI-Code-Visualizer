<script setup lang="ts">
import { nextTick, onMounted, ref } from 'vue'
import { useDiagramStore } from '@/stores/diagramStore'
import { formatDateTime } from '@/utils/format'
import type { DiagramHistoryItem } from '@/types'

const props = defineProps<{ projectId: string }>()

const diagramStore = useDiagramStore()

const showSaveConfirm = ref(false)
const pendingHistoryId = ref<string | null>(null)

const typeLabels: Record<string, string> = {
  flowchart: '流程图',
  sequenceDiagram: '时序图',
  stateDiagram: '状态图',
  classDiagram: '类图',
}

onMounted(() => {
  diagramStore.fetchHistory(props.projectId)
})

function onSelect(item: DiagramHistoryItem): void {
  if (diagramStore.dirty) {
    pendingHistoryId.value = item.id
    showSaveConfirm.value = true
  } else {
    diagramStore.loadHistoryItem(props.projectId, item.id)
  }
}

async function onConfirmSave(): Promise<void> {
  const id = pendingHistoryId.value
  showSaveConfirm.value = false
  pendingHistoryId.value = null
  if (!id) return
  await diagramStore.saveDiagram(props.projectId)          // 1. 保存当前编辑
  await diagramStore.loadHistoryItem(props.projectId, id)  // 2. 加载选中的历史图
}

function onConfirmClose(): void {
  showSaveConfirm.value = false
  pendingHistoryId.value = null
}

async function onDelete(item: DiagramHistoryItem): Promise<void> {
  await diagramStore.deleteHistoryItem(props.projectId, item.id)
}

const editingId = ref<string | null>(null)
const editingTitle = ref('')

async function startEdit(item: DiagramHistoryItem): Promise<void> {
  editingId.value = item.id
  editingTitle.value = item.title
  await nextTick()
  // 聚焦输入框，确保点击别处时触发 blur 取消编辑
  document.querySelector<HTMLInputElement>('.history-title-input')?.focus()
}

async function commitEdit(): Promise<void> {
  const id = editingId.value
  const title = editingTitle.value.trim()
  editingId.value = null
  if (!id || !title) return
  await diagramStore.renameHistoryItem(props.projectId, id, title)
}

function cancelEdit(): void {
  editingId.value = null
  editingTitle.value = ''
}
</script>

<template>
  <section class="page-card history-card">
    <div class="history-header app-panel-title">
      <div>
        <h3 class="section-title">历史图</h3>
        <p class="muted">共 {{ diagramStore.history.length }} 条</p>
      </div>
    </div>

    <div v-if="diagramStore.historyLoading" class="muted">加载中…</div>
    <div v-else-if="diagramStore.historyError" class="history-error">{{ diagramStore.historyError }}</div>
    <div v-else-if="diagramStore.history.length === 0" class="muted">暂无历史图</div>

    <ul v-else class="history-list">
      <li
        v-for="item in diagramStore.history"
        :key="item.id"
        class="history-item"
        :class="{ active: item.id === diagramStore.currentDiagram?.id }"
        @click="onSelect(item)"
      >
        <div class="history-item-body">
          <div class="history-item-title" @click.stop @dblclick="startEdit(item)">
            <input
              v-if="editingId === item.id"
              v-model="editingTitle"
              class="history-title-input"
              @keydown.enter.prevent="commitEdit"
              @blur="cancelEdit"
              @click.stop
            />
            <template v-else>{{ item.title }}</template>
          </div>
          <div class="history-item-meta">
            {{ typeLabels[item.type] || item.type }} · v{{ item.version }} · {{ formatDateTime(item.updatedAt) }}
            <span v-if="item.outdated" class="badge">已过期</span>
          </div>
        </div>
        <button class="history-item-delete" title="删除历史图" @click.stop="onDelete(item)">×</button>
      </li>
    </ul>

    <!-- 未保存编辑确认弹窗 -->
    <div v-if="showSaveConfirm" class="modal-overlay">
      <div class="modal-dialog">
        <h3 class="modal-title">未保存的编辑</h3>
        <p class="modal-text">当前图表有未保存的编辑，加载历史图会丢失这些改动。是否先保存？</p>
        <div class="modal-actions">
          <button class="btn-secondary" @click="onConfirmClose">关闭</button>
          <button class="btn-primary" @click="onConfirmSave">保存</button>
        </div>
      </div>
    </div>
  </section>
</template>

<style scoped>
.history-card {
  padding: 6px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  background: var(--bg-sidebar);
  height: 100%;
}

.history-header p {
  margin: 1px 0 0;
  font-size: 10px;
}

.history-list {
  list-style: none;
  margin: 0;
  padding: 0;
  flex: 1;
  min-height: 0;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 4px;
}

.history-item {
  display: flex;
  align-items: flex-start;
  gap: 4px;
  padding: 6px;
  border: 1px solid var(--border);
  border-radius: var(--radius-sm);
  background: var(--panel);
  cursor: pointer;
}

.history-item-body {
  flex: 1;
  min-width: 0;
}

.history-item-delete {
  flex-shrink: 0;
  width: 18px;
  height: 18px;
  padding: 0;
  border: none;
  background: transparent;
  color: var(--text-muted);
  font-size: 16px;
  line-height: 1;
  cursor: pointer;
}

.history-item-delete:hover {
  color: #efb7b0;
}

.history-item:hover {
  border-color: var(--border-strong);
}

.history-item.active {
  border-color: var(--primary);
}

.history-item-title {
  font-size: 12px;
  font-weight: 600;
}

.history-title-input {
  width: 100%;
  padding: 2px 4px;
  font-size: 12px;
  font-weight: 600;
  border: 1px solid var(--primary);
  border-radius: var(--radius-sm);
  background: var(--panel);
  color: var(--text-primary);
}

.history-item-meta {
  font-size: 10px;
  color: var(--text-muted);
  margin-top: 2px;
}

.history-error {
  color: #efb7b0;
  font-size: 11px;
}

/* 未保存编辑确认弹窗 */
.modal-overlay {
  position: fixed;
  inset: 0;
  background: rgba(0, 0, 0, 0.35);
  display: flex;
  align-items: center;
  justify-content: center;
  z-index: 999;
}

.modal-dialog {
  background: var(--panel);
  border: 1px solid var(--border);
  border-radius: var(--radius);
  padding: 16px;
  min-width: 320px;
  max-width: 90vw;
  box-shadow: var(--shadow-dropdown);
}

.modal-title {
  margin: 0 0 8px;
  font-size: 13px;
  font-weight: 600;
}

.modal-text {
  margin: 0;
  font-size: 12px;
  color: var(--text-muted);
  line-height: 1.5;
}

.modal-actions {
  display: flex;
  justify-content: flex-end;
  gap: 8px;
  margin-top: 16px;
}
</style>
