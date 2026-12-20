<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { askProjectApi, fetchQuestionApi, fetchQuestionHistoryApi, type Evidence, type QuestionRecord } from '@/api/qa'
import type { IndexedFunction } from '@/types'
import { formatDateTime } from '@/utils/format'

const props = defineProps<{
  projectId: string
  ready: boolean
  focusedFunction?: IndexedFunction | null
  scopeSequence?: number
}>()
const emit = defineEmits<{ locate: [evidence: Evidence, revision: string | null]; clearSource: [] }>()
const question = ref('')
const record = ref<QuestionRecord | null>(null)
const history = ref<QuestionRecord[]>([])
const pending = ref(false)
const loadingHistory = ref(true)
const loadingRecord = ref(false)
const error = ref('')
const controller = new AbortController()
let selection = 0
let submission = 0

watch(() => props.scopeSequence, () => {
  selection += 1
  submission += 1
  pending.value = false
  loadingRecord.value = false
  clearCurrentRecord()
  error.value = ''
}, { flush: 'sync' })
const statusLabels = {
  answered: '已回答',
  insufficient_evidence: '证据不足',
  failed: '回答失败',
}

function clearCurrentRecord(): void {
  record.value = null
  emit('clearSource')
}

function belongsToProject(item: QuestionRecord): boolean {
  return !controller.signal.aborted && String(item.project_id) === props.projectId
}

function errorText(cause: unknown, fallback: string): string {
  return cause instanceof Error ? cause.message : fallback
}

async function loadHistory(): Promise<void> {
  try {
    const saved = (await fetchQuestionHistoryApi(props.projectId, controller.signal)).filter(belongsToProject)
    if (!controller.signal.aborted) {
      const currentIds = new Set(history.value.map((item) => item.id))
      history.value = [...history.value, ...saved.filter((item) => !currentIds.has(item.id))].slice(0, 100)
    }
  } catch (cause) {
    if (!controller.signal.aborted) error.value = errorText(cause, '问答历史加载失败')
  } finally {
    if (!controller.signal.aborted) loadingHistory.value = false
  }
}

async function submit(): Promise<void> {
  if (!props.ready || pending.value) return
  const text = question.value.trim()
  const length = [...text].length
  if (length < 2 || length > 4000) {
    error.value = '请输入 2 至 4000 个字符的问题。'
    return
  }
  clearCurrentRecord()
  const selected = ++selection
  const request = ++submission
  const scope = props.focusedFunction
  loadingRecord.value = false
  pending.value = true
  error.value = ''
  try {
    const result = scope
      ? await askProjectApi(props.projectId, text, controller.signal, scope)
      : await askProjectApi(props.projectId, text, controller.signal)
    if (!belongsToProject(result)) return
    history.value = [result, ...history.value.filter((item) => item.id !== result.id)].slice(0, 100)
    if (selection === selected) {
      record.value = result
      if (question.value.trim() === text) question.value = ''
    }
  } catch (cause) {
    if (!controller.signal.aborted && selection === selected) error.value = errorText(cause, '提问失败')
  } finally {
    if (!controller.signal.aborted && submission === request) pending.value = false
  }
}

async function openRecord(id: number): Promise<void> {
  if (record.value?.id === id) return
  clearCurrentRecord()
  const selected = ++selection
  loadingRecord.value = true
  error.value = ''
  try {
    const result = await fetchQuestionApi(id, controller.signal)
    if (selection === selected && belongsToProject(result)) record.value = result
  } catch (cause) {
    if (!controller.signal.aborted && selection === selected) error.value = errorText(cause, '问答记录加载失败')
  } finally {
    if (!controller.signal.aborted && selection === selected) loadingRecord.value = false
  }
}

onMounted(loadHistory)
onBeforeUnmount(() => controller.abort())
</script>

<template>
  <section class="page-card question-panel" aria-label="项目源码问答">
    <form aria-label="源码问答" @submit.prevent="submit">
      <textarea
        v-model="question"
        aria-label="问答问题"
        placeholder="例如，用户登录时系统会检查什么？"
        rows="3"
        :disabled="pending || !ready"
      />
      <button class="btn-primary" type="submit" :disabled="pending || !ready">
        {{ pending ? '正在回答…' : '提问' }}
      </button>
      <p v-if="focusedFunction" class="muted">
        取证范围 {{ focusedFunction.name }} · {{ focusedFunction.filePath }}:{{ focusedFunction.startLine }}–{{ focusedFunction.endLine }}
      </p>
      <p v-if="!ready" class="muted">请先完成当前源码的解析。</p>
    </form>

    <p v-if="error" class="qa-error" role="alert">{{ error }}</p>
    <p v-if="loadingRecord" class="muted" role="status">正在读取历史记录…</p>
    <article v-if="record" :key="record.id" class="qa-response" aria-live="polite">
      <h3>{{ record.question }}</h3>
      <p class="muted">{{ statusLabels[record.status] }} · {{ formatDateTime(record.created_at) }}</p>
      <p v-if="record.source_revision" class="muted">源码版本 {{ record.source_revision }}</p>
      <p v-if="record.inference?.mode === 'index'" class="muted">索引定位 · 未调用模型</p>
      <p v-if="record.inference?.branch_check === 'unverified'" class="muted">分支结论待核验，请逐条对照引用源码。</p>
      <p class="qa-answer">{{ record.status === 'insufficient_evidence' ? '现有代码证据不足，无法确定答案。' : record.answer }}</p>
      <p v-if="record.reason" class="qa-reason">{{ record.reason }}</p>
      <template v-for="(item, index) in record.evidence" :key="item.id ?? index">
        <button
          class="btn-secondary" @click="emit('locate', item, record.source_revision)"
        >依据 {{ item.id ?? index + 1 }}</button>
        <details>
        <summary>
          [{{ item.id ?? index + 1 }}] {{ item.file }}:{{ item.start_line }}–{{ item.end_line }}
          <span v-if="item.symbol" class="muted"> · {{ item.symbol }}</span>
        </summary>
        <pre><code>{{ item.content }}</code></pre>
        </details>
      </template>
    </article>

    <section class="qa-history" aria-label="问答历史">
      <h3>问答历史</h3>
      <p v-if="loadingHistory" class="muted" role="status">正在加载…</p>
      <p v-else-if="!history.length" class="muted">暂无问答记录</p>
      <ul v-else>
        <li v-for="item in history" :key="item.id">
          <button
            class="btn-secondary"
            :aria-current="record?.id === item.id ? 'true' : undefined"
            @click="openRecord(item.id)"
          >{{ item.question }}</button>
        </li>
      </ul>
    </section>
  </section>
</template>

<style scoped>
.question-panel {
  display: grid;
  align-content: start;
  gap: 12px;
  flex: 1;
  min-height: 0;
  padding: 10px;
  overflow: auto;
  background: var(--bg-sidebar);
  overflow-wrap: anywhere;
}

form, .qa-response, .qa-history ul {
  display: grid;
  gap: 6px;
}

form textarea {
  min-width: 0;
  padding: 6px;
  resize: vertical;
}

p, h3, pre {
  margin: 0;
}

h3 {
  font-size: 14px;
}

.muted, summary {
  font-size: 12px;
}

.qa-response, .qa-history {
  padding-top: 10px;
  border-top: 1px solid var(--border);
}

.qa-answer {
  white-space: pre-wrap;
}

.qa-error, .qa-reason {
  color: var(--btn-danger-text);
}

summary {
  cursor: pointer;
}

pre {
  max-height: 230px;
  overflow: auto;
  padding: 6px;
}

.qa-history ul {
  margin: 6px 0 0;
  padding: 0;
  list-style: none;
}

.qa-history button {
  width: 100%;
  white-space: normal;
  justify-content: flex-start;
  text-align: left;
  line-height: 1.4;
  overflow-wrap: anywhere;
}

.qa-history button[aria-current='true'] {
  border-color: var(--primary);
}
</style>
