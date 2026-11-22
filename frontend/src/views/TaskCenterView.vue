<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from 'vue'
import { useRouter } from 'vue-router'
import { fetchTasksApi, retryTaskApi } from '@/api/task'
import type { TaskItem } from '@/types'
import { formatDateTime } from '@/utils/format'

const router = useRouter()
const tasks = ref<TaskItem[]>([])
const total = ref(0)
const loading = ref(false)
const error = ref('')
const notice = ref('')
const selectedId = ref<number | null>(null)
let pollTimer: number | null = null

const selectedTask = computed(() => tasks.value.find((item) => item.id === selectedId.value) ?? null)

const runningCount = computed(() => tasks.value.filter((item) => ['pending', 'running'].includes(item.status)).length)
const failedCount = computed(() => tasks.value.filter((item) => item.status === 'failed').length)

function stageLabel(stage: string): string {
  const map: Record<string, string> = {
    queued: '排队中',
    parsing: '解析中',
    analyzing: '分析中',
    saving: '保存中',
    finished: '已完成',
    failed: '失败',
    timeout: '超时',
    interrupted: '中断',
  }
  return map[stage] ?? stage
}

function statusLabel(status: string): string {
  const map: Record<string, string> = {
    pending: '等待执行',
    running: '执行中',
    success: '成功',
    failed: '失败',
  }
  return map[status] ?? status
}

function taskTypeLabel(type: string): string {
  const map: Record<string, string> = {
    parse: '解析',
    sync: '同步',
    diagram: '图表分析',
  }
  return map[type] ?? type
}

function badgeClass(status: string): string {
  if (status === 'success') return 'badge-ok'
  if (status === 'failed') return 'badge-err'
  if (status === 'running') return 'badge-run'
  return 'badge-idle'
}

async function loadTasks(): Promise<void> {
  try {
    const result = await fetchTasksApi({ page: 1, pageSize: 50 })
    tasks.value = result.list
    total.value = result.total
    error.value = ''
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '加载任务失败'
  }
}

async function handleRefresh(): Promise<void> {
  loading.value = true
  notice.value = ''
  await loadTasks()
  loading.value = false
}

async function handleRetry(task: TaskItem): Promise<void> {
  loading.value = true
  notice.value = ''
  error.value = ''
  try {
    const created = await retryTaskApi(task.id)
    notice.value = `已创建重试任务 #${created.id}`
    await loadTasks()
    selectedId.value = created.id
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '重试失败'
  } finally {
    loading.value = false
  }
}

function selectTask(task: TaskItem): void {
  selectedId.value = task.id
}

onMounted(() => {
  void handleRefresh()
  pollTimer = window.setInterval(loadTasks, 3000)
})

onUnmounted(() => {
  if (pollTimer) window.clearInterval(pollTimer)
})
</script>

<template>
  <main class="page-shell task-page">
    <header class="page-card page-header">
      <div class="header-left">
        <span class="badge">任务中心</span>
        <div>
          <h1>后台分析任务</h1>
          <p class="muted">查看任务进度、失败原因，并对失败任务手动重试</p>
        </div>
      </div>
      <div class="toolbar">
        <button class="btn-secondary" @click="router.push('/projects')">返回项目</button>
        <button class="btn-primary" :disabled="loading" @click="handleRefresh">{{ loading ? '刷新中…' : '刷新' }}</button>
      </div>
    </header>

    <section class="grid-3 stats-row">
      <div class="page-card stat"><span class="muted">任务总数</span><strong>{{ total }}</strong></div>
      <div class="page-card stat"><span class="muted">进行中</span><strong>{{ runningCount }}</strong></div>
      <div class="page-card stat"><span class="muted">失败 / 超时 / 中断</span><strong>{{ failedCount }}</strong></div>
    </section>

    <div v-if="error" class="page-card notice error">{{ error }}</div>
    <div v-if="notice" class="page-card notice info">{{ notice }}</div>

    <section class="page-card content-card">
      <div class="task-list">
        <div
          v-for="task in tasks"
          :key="task.id"
          class="task-item"
          :class="{ active: task.id === selectedId }"
          @click="selectTask(task)"
        >
          <div class="task-main">
            <div class="task-top">
              <span class="task-id">#{{ task.id }}</span>
              <span class="badge">{{ taskTypeLabel(task.taskType) }}</span>
              <span class="badge" :class="badgeClass(task.status)">{{ statusLabel(task.status) }}</span>
              <span class="badge">{{ stageLabel(task.stage) }}</span>
              <span class="retry-tag" v-if="task.retryOf">重试自 #{{ task.retryOf }}</span>
            </div>
            <p class="task-message">{{ task.message || '—' }}</p>
            <div class="track"><div class="bar" :style="{ width: `${task.progress}%` }" /></div>
            <div class="task-meta">
              <span>{{ task.progress }}%</span>
              <span>创建：{{ formatDateTime(task.createdAt) }}</span>
              <span v-if="task.finishedAt">完成：{{ formatDateTime(task.finishedAt) }}</span>
            </div>
          </div>
        </div>
        <div v-if="!tasks.length" class="empty-block">暂无任务记录。</div>
      </div>

      <aside class="task-detail">
        <template v-if="selectedTask">
          <h3 class="section-title">任务 #{{ selectedTask.id }}</h3>
          <dl class="detail-grid">
            <dt>类型</dt><dd>{{ taskTypeLabel(selectedTask.taskType) }}</dd>
            <dt>状态</dt><dd>{{ statusLabel(selectedTask.status) }}</dd>
            <dt>阶段</dt><dd>{{ stageLabel(selectedTask.stage) }}</dd>
            <dt>进度</dt><dd>{{ selectedTask.progress }}%</dd>
            <dt>所属项目</dt><dd>#{{ selectedTask.projectId }}</dd>
            <dt v-if="selectedTask.retryOf">重试自</dt><dd v-if="selectedTask.retryOf">#{{ selectedTask.retryOf }}</dd>
            <dt>创建时间</dt><dd>{{ formatDateTime(selectedTask.createdAt) }}</dd>
            <dt v-if="selectedTask.finishedAt">完成时间</dt><dd v-if="selectedTask.finishedAt">{{ formatDateTime(selectedTask.finishedAt) }}</dd>
          </dl>
          <div class="detail-message">
            <span class="muted">说明</span>
            <p>{{ selectedTask.message || '—' }}</p>
          </div>
          <div v-if="selectedTask.resultJson" class="detail-message">
            <span class="muted">结果</span>
            <pre>{{ JSON.stringify(selectedTask.resultJson, null, 2) }}</pre>
          </div>
          <div class="detail-actions">
            <button
              v-if="selectedTask.taskType === 'diagram' && selectedTask.status === 'failed'"
              class="btn-primary"
              :disabled="loading"
              @click="handleRetry(selectedTask)"
            >重试</button>
            <button class="btn-secondary" @click="selectedId = null">关闭</button>
          </div>
        </template>
        <div v-else class="empty-block">点击左侧任务查看详情。</div>
      </aside>
    </section>
  </main>
</template>

<style scoped>
.task-page {
  display: grid;
  grid-template-rows: auto auto auto minmax(0, 1fr);
  gap: 4px;
}

.page-header,
.content-card {
  padding: 6px 8px;
}

.page-header {
  min-height: var(--titlebar-height);
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 6px;
  background: var(--bg-elevated);
}

.header-left {
  display: flex;
  align-items: center;
  gap: 6px;
}

.page-header h1 {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
}

.page-header p {
  margin: 2px 0 0;
  font-size: 10px;
}

.stats-row {
  min-height: 0;
}

.stat {
  padding: 8px;
  display: grid;
  gap: 2px;
  background: var(--bg-elevated);
}

.stat strong {
  font-size: 16px;
}

.content-card {
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(0, 1.4fr) minmax(260px, 1fr);
  gap: 4px;
  background: var(--bg-elevated);
  overflow: hidden;
}

.task-list {
  min-height: 0;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 2px;
}

.task-item {
  padding: 6px 8px;
  background: var(--panel-muted);
  border: 1px solid rgba(255, 255, 255, 0.04);
  cursor: pointer;
}

.task-item.active {
  border-color: var(--primary);
}

.task-top {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px;
}

.task-id {
  font-weight: 600;
  font-size: 11px;
  color: var(--text-soft);
}

.retry-tag {
  font-size: 10px;
  color: var(--muted);
}

.task-message {
  margin: 4px 0;
  font-size: 11px;
  color: var(--text);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}

.track {
  height: 3px;
  background: rgba(255, 255, 255, 0.06);
  border-radius: 999px;
  overflow: hidden;
}

.bar {
  height: 100%;
  background: linear-gradient(90deg, var(--primary), #3ea6ff);
}

.task-meta {
  display: flex;
  gap: 10px;
  margin-top: 4px;
  font-size: 10px;
  color: var(--muted);
}

.task-detail {
  min-height: 0;
  overflow: auto;
  padding: 8px;
  background: var(--panel-muted);
  display: flex;
  flex-direction: column;
  gap: 8px;
}

.detail-grid {
  display: grid;
  grid-template-columns: auto 1fr;
  gap: 4px 8px;
  margin: 0;
  font-size: 11px;
}

.detail-grid dt {
  color: var(--muted);
}

.detail-grid dd {
  margin: 0;
  color: var(--text);
}

.detail-message {
  display: grid;
  gap: 4px;
  font-size: 11px;
}

.detail-message p {
  margin: 0;
  color: var(--text);
  white-space: pre-wrap;
  word-break: break-word;
}

.detail-message pre {
  margin: 0;
  padding: 6px;
  background: rgba(0, 0, 0, 0.25);
  border-radius: var(--radius-sm);
  font-size: 10px;
  overflow: auto;
  max-height: 200px;
  color: var(--text-soft);
}

.detail-actions {
  display: flex;
  gap: 4px;
  margin-top: auto;
}

.badge-ok {
  color: #5eead4;
}

.badge-err {
  color: #fca5a5;
}

.badge-run {
  color: #93c5fd;
}

.badge-idle {
  color: var(--text-soft);
}

.empty-block {
  min-height: 80px;
  display: grid;
  place-items: center;
  color: var(--muted);
  border: 1px dashed rgba(255, 255, 255, 0.08);
  border-radius: var(--radius);
  font-size: 11px;
}

@media (max-width: 900px) {
  .content-card {
    grid-template-columns: 1fr;
    grid-template-rows: minmax(0, 1fr) auto;
  }
}
</style>
