<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { parseProjectApi } from '@/api/project'
import { fetchTaskDetailApi, fetchTasksApi, retryTaskApi } from '@/api/task'
import type { TaskItem } from '@/types'
import { formatDateTime } from '@/utils/format'

const route = useRoute()
const router = useRouter()
const pageSize = 50
const tasks = ref<TaskItem[]>([])
const total = ref(0)
const listLoading = ref(false)
const detailLoading = ref(false)
const actionPending = ref(false)
const listError = ref('')
const detailError = ref('')
const notice = ref('')
const lookupId = ref('')
const selectedTask = ref<TaskItem | null>(null)
let listSequence = 0
let detailSequence = 0
let pollTimer: number
let active = true

function positiveId(value: unknown): number | null {
  if (typeof value !== 'string' && typeof value !== 'number') return null
  const id = Number(value)
  return Number.isSafeInteger(id) && id > 0 ? id : null
}

const selectedId = computed(() => positiveId(route.query.taskId))
const page = computed(() => positiveId(route.query.page) ?? 1)
const pageCount = computed(() => Math.max(1, Math.ceil(total.value / pageSize)))
const runningCount = computed(() => tasks.value.filter((item) => ['pending', 'running'].includes(item.status)).length)
const failedCount = computed(() => tasks.value.filter((item) => item.status === 'failed').length)
const result = computed(() => selectedTask.value?.resultJson)
const scope = computed(() => result.value?.analysis_scope)
const diagnostics = computed(() => result.value?.diagnostics?.filter((item) => ['failed', 'partial'].includes(item.status)) ?? [])
const parseStats = computed(() => {
  const stats = result.value
  if (!stats) return []
  return [
    { label: '文件', count: stats.source_files },
    { label: 'Python 文件', count: stats.python_files },
    { label: '符号', count: stats.symbols },
    { label: '代码块', count: stats.chunks },
    { label: '依赖', count: stats.dependencies },
  ].filter(({ count }) => typeof count === 'number')
})

function stageLabel(stage: string): string {
  const labels: Record<string, string> = {
    queued: '排队中', parsing: '解析中', analyzing: '分析中', saving: '保存中',
    finished: '已完成', failed: '失败', timeout: '超时', interrupted: '中断',
  }
  return labels[stage] ?? stage
}

function statusLabel(status: string): string {
  const labels: Record<string, string> = { pending: '等待执行', running: '执行中', success: '成功', failed: '失败' }
  return labels[status] ?? status
}

function taskTypeLabel(type: string): string {
  const labels: Record<string, string> = { parse: '解析', sync: '同步', diagram: '图表分析' }
  return labels[type] ?? type
}

function badgeClass(status: string): string {
  const classes: Record<string, string> = { success: 'badge-ok', failed: 'badge-err', running: 'badge-run' }
  return classes[status] ?? 'badge-idle'
}

async function loadTasks(): Promise<void> {
  const requestedPage = page.value
  const sequence = ++listSequence
  const isCurrent = () => active && requestedPage === page.value && sequence === listSequence
  listLoading.value = true
  try {
    const response = await fetchTasksApi({ page: requestedPage, pageSize })
    if (!isCurrent()) return
    total.value = response.total
    tasks.value = response.list
    listError.value = ''
    if (requestedPage > pageCount.value) {
      await router.replace({ query: { ...route.query, page: pageCount.value } })
    }
  } catch (cause) {
    if (isCurrent()) listError.value = cause instanceof Error ? cause.message : '加载任务失败'
  } finally {
    if (isCurrent()) listLoading.value = false
  }
}

async function loadDetail(): Promise<void> {
  const id = selectedId.value
  const sequence = ++detailSequence
  if (id === null) {
    detailLoading.value = false
    return
  }
  const isCurrent = () => active && id === selectedId.value && sequence === detailSequence
  detailLoading.value = true
  try {
    const task = await fetchTaskDetailApi(id)
    if (!isCurrent()) return
    if (task.id !== id) throw new Error('任务编号与请求不一致')
    selectedTask.value = task
    detailError.value = ''
  } catch (cause) {
    if (isCurrent()) detailError.value = cause instanceof Error ? cause.message : '读取任务详情失败'
  } finally {
    if (isCurrent()) detailLoading.value = false
  }
}

function refresh(): void {
  void loadTasks()
  void loadDetail()
}

function selectTask(id: number | null): void {
  void router.push({ query: { ...route.query, taskId: id ?? undefined } })
}

function findTask(): void {
  const id = positiveId(lookupId.value)
  if (id !== null) selectTask(id)
}

function changePage(next: number): void {
  if (next >= 1 && next <= pageCount.value) {
    void router.push({ query: { ...route.query, page: next } })
  }
}

async function runTaskAction(task: TaskItem, action: () => Promise<number>): Promise<void> {
  if (actionPending.value) return
  actionPending.value = true
  notice.value = ''
  detailError.value = ''
  try {
    const id = await action()
    if (!active) return
    notice.value = '已提交新任务 #' + id
    if (selectedId.value === task.id) selectTask(id)
    void loadTasks()
  } catch (cause) {
    if (active && selectedId.value === task.id) {
      notice.value = cause instanceof Error ? cause.message : '任务提交失败'
      void loadDetail()
    }
  } finally {
    if (active) actionPending.value = false
  }
}

function retry(task: TaskItem): void {
  if (task.canRetry) void runTaskAction(task, async () => (await retryTaskApi(task.id)).id)
}

function reparse(task: TaskItem): void {
  void runTaskAction(task, async () => (await parseProjectApi(String(task.projectId), 'async')).task_id)
}

watch(page, () => {
  tasks.value = []
  void loadTasks()
}, { immediate: true })
watch(selectedId, (id) => {
  selectedTask.value = null
  detailError.value = ''
  lookupId.value = id === null ? '' : String(id)
  void loadDetail()
}, { immediate: true })

onMounted(() => {
  pollTimer = window.setInterval(() => {
    if (!listLoading.value) void loadTasks()
    if (!detailLoading.value) void loadDetail()
  }, 3000)
})

onUnmounted(() => {
  active = false
  window.clearInterval(pollTimer)
})
</script>

<template>
  <main class="page-shell task-page">
    <header class="page-card page-header">
      <h1>后台任务</h1>
      <div class="toolbar">
        <form class="toolbar task-lookup" @submit.prevent="findTask">
          <input v-model="lookupId" aria-label="任务编号" inputmode="numeric" placeholder="任务编号" />
          <button class="btn-secondary" type="submit">查找任务</button>
        </form>
        <RouterLink class="btn-secondary" to="/projects">返回项目</RouterLink>
        <button class="btn-primary" @click="refresh">刷新</button>
      </div>
    </header>

    <section class="grid-3 stats-row">
      <div class="page-card stat"><span class="muted">任务总数</span><strong>{{ total }}</strong></div>
      <div class="page-card stat"><span class="muted">本页进行中</span><strong>{{ runningCount }}</strong></div>
      <div class="page-card stat"><span class="muted">本页失败、超时和中断</span><strong>{{ failedCount }}</strong></div>
    </section>

    <div v-if="listError" class="page-card notice error">{{ listError }}</div>
    <div v-if="notice" class="page-card notice info" role="status">{{ notice }}</div>

    <section class="page-card content-card">
      <div class="task-column">
        <nav class="toolbar pagination" aria-label="任务分页">
          <button class="btn-secondary" :disabled="page <= 1" @click="changePage(page - 1)">上一页</button>
          <span>第 {{ page }} / {{ pageCount }} 页</span>
          <button class="btn-secondary" :disabled="page >= pageCount" @click="changePage(page + 1)">下一页</button>
        </nav>
        <div class="task-list">
          <button
            v-for="task in tasks"
            :key="task.id"
            type="button"
            class="task-item"
            :class="{ active: task.id === selectedId }"
            @click="selectTask(task.id)"
          >
            <div class="task-top">
              <span class="task-id">#{{ task.id }}</span>
              <span class="badge">{{ taskTypeLabel(task.taskType) }}</span>
              <span class="badge" :class="badgeClass(task.status)">{{ task.timeoutPending ? '超时收尾中' : statusLabel(task.status) }}</span>
              <span class="badge">{{ stageLabel(task.stage) }}</span>
              <span v-if="task.retryOf" class="retry-tag">重试自 #{{ task.retryOf }}</span>
            </div>
            <p class="task-message">{{ task.message || '—' }}</p>
            <div class="track"><div class="bar" :style="{ width: task.progress + '%' }" /></div>
            <div class="task-meta">
              <span>{{ task.progress }}%</span>
              <span>创建于 {{ formatDateTime(task.createdAt) }}</span>
            </div>
          </button>
          <div v-if="!tasks.length" class="empty-block">{{ listLoading ? '正在加载任务…' : '暂无任务记录。' }}</div>
        </div>
      </div>

      <aside class="task-detail">
        <p v-if="detailError" class="notice error">{{ detailError }}</p>
        <template v-if="selectedTask">
          <h3 class="section-title">任务 #{{ selectedTask.id }}</h3>
          <dl class="detail-grid">
            <dt>类型</dt><dd>{{ taskTypeLabel(selectedTask.taskType) }}</dd>
            <dt>状态</dt><dd>{{ selectedTask.timeoutPending ? '超时收尾中' : statusLabel(selectedTask.status) }}</dd>
            <dt>阶段</dt><dd>{{ stageLabel(selectedTask.stage) }}</dd>
            <dt>进度</dt><dd>{{ selectedTask.progress }}%</dd>
            <dt>所属项目</dt><dd>#{{ selectedTask.projectId }}</dd>
            <dt>代码索引版本</dt><dd>{{ result?.code_version || '未记录' }}</dd>
            <template v-if="selectedTask.taskType === 'diagram'">
              <dt>分析范围</dt>
              <dd>{{ scope ? { project: '全项目', files: '所选文件', function: '指定函数' }[scope.kind] : '未记录' }}</dd>
              <dt>文件路径</dt><dd>{{ scope?.paths?.join('、') || '未记录' }}</dd>
              <template v-if="scope?.function || !scope">
                <dt>函数</dt><dd>{{ scope?.function?.qualified_name || '未记录' }}</dd>
              </template>
            </template>
            <template v-if="selectedTask.retryOf">
              <dt>重试自</dt><dd><button class="btn-secondary" @click="selectTask(selectedTask.retryOf)">#{{ selectedTask.retryOf }}</button></dd>
            </template>
            <dt>创建时间</dt><dd>{{ formatDateTime(selectedTask.createdAt) }}</dd>
            <template v-if="selectedTask.finishedAt"><dt>结束时间</dt><dd>{{ formatDateTime(selectedTask.finishedAt) }}</dd></template>
          </dl>
          <div class="detail-message">
            <span class="muted">{{ selectedTask.status === 'failed' ? '失败原因' : '说明' }}</span>
            <p>{{ selectedTask.message || '—' }}</p>
          </div>
          <dl v-if="parseStats.length" class="detail-grid" aria-label="解析统计">
            <template v-for="stat in parseStats" :key="stat.label"><dt>{{ stat.label }}</dt><dd>{{ stat.count }}</dd></template>
          </dl>
          <p v-if="result?.retained_old_index">已保留此前的索引。</p>
          <ul v-if="diagnostics.length">
            <li v-for="item in diagnostics" :key="item.relative_path">{{ item.relative_path }} · {{ item.message }}</li>
          </ul>
          <p v-if="selectedTask.status === 'failed' && selectedTask.retryReason" class="muted">{{ selectedTask.retryReason }}</p>
          <div class="detail-actions">
            <RouterLink
              v-if="selectedTask.diagramId"
              class="btn-primary"
              :to="{ path: '/workspace/' + selectedTask.projectId, query: { diagramId: selectedTask.diagramId, ...(result?.diagram_version ? { version: result.diagram_version } : {}) } }"
            >打开图表 #{{ selectedTask.diagramId }}</RouterLink>
            <button v-if="selectedTask.canRetry" class="btn-primary" :disabled="actionPending" @click="retry(selectedTask)">重试</button>
            <button
              v-if="selectedTask.taskType === 'parse' && selectedTask.status === 'failed' && !selectedTask.canRetry"
              class="btn-secondary" :disabled="actionPending" @click="reparse(selectedTask)"
            >重新解析</button>
            <RouterLink
              v-if="selectedTask.taskType === 'diagram' && selectedTask.status === 'failed' && !selectedTask.canRetry"
              class="btn-secondary" :to="'/workspace/' + selectedTask.projectId"
            >重新提交分析</RouterLink>
            <button class="btn-secondary" @click="selectTask(null)">关闭</button>
          </div>
        </template>
        <div v-else-if="!detailError" class="empty-block">{{ detailLoading ? '正在读取详情…' : '选择任务或输入任务编号查看详情。' }}</div>
      </aside>
    </section>
  </main>
</template>


<style scoped>
.task-page {
  display: flex;
  flex-direction: column;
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

.page-header h1 {
  margin: 0;
  font-size: 13px;
  font-weight: 600;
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
  flex: 1;
  min-height: 0;
  display: grid;
  grid-template-columns: minmax(0, 1.4fr) minmax(260px, 1fr);
  gap: 4px;
  background: var(--bg-elevated);
  overflow: hidden;
}

.task-column {
  min-height: 0;
  display: grid;
  grid-template-rows: auto minmax(0, 1fr);
}

.pagination {
  padding: 4px 0;
  justify-content: center;
}

.task-lookup input {
  max-width: 10rem;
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
  text-align: left;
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

.detail-actions {
  display: flex;
  gap: 4px;
  margin-top: auto;
  flex-wrap: wrap;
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
@media (max-width: 640px) {
  .content-card {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: minmax(140px, 1fr) minmax(140px, 1fr);
  }
}
</style>
