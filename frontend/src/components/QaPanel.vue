<script setup lang="ts">
import { computed, ref } from 'vue'
import CodeBlock from '@/components/CodeBlock.vue'
import { useAnalysisStore } from '@/stores/analysisStore'

const props = defineProps<{ projectId: string }>()

const analysisStore = useAnalysisStore()
const question = ref('')
const validationMessage = ref('')

const selectedFunction = computed(() =>
  analysisStore.functions.find((f) => f.id === analysisStore.selectedFunctionId),
)

function submit(): void {
  validationMessage.value = ''
  if (analysisStore.asking) return
  const q = question.value.trim()
  if (!q) {
    validationMessage.value = '请输入问题。'
    return
  }
  if (!analysisStore.selectedFunctionId) {
    validationMessage.value = '请先在顶部选择函数。'
    return
  }
  analysisStore.askQuestion(props.projectId, q)
}
</script>

<template>
  <section class="page-card qa-card">
    <div class="qa-header app-panel-title">
      <div>
        <h3 class="section-title">问答</h3>
        <p class="muted">
          针对函数：{{ selectedFunction ? `${selectedFunction.name} — ${selectedFunction.filePath}` : '未选择' }}
        </p>
      </div>
      <span class="badge">代码证据</span>
    </div>

    <textarea v-model="question" placeholder="请输入关于当前函数/代码的问题" />
    <p v-if="validationMessage" class="validation-message">{{ validationMessage }}</p>
    <button class="btn-primary" :disabled="analysisStore.asking" @click="submit">
      {{ analysisStore.asking ? '回答中...' : '提问' }}
    </button>

    <div v-if="analysisStore.askError" class="qa-error">{{ analysisStore.askError }}</div>

    <div v-if="analysisStore.answer" class="qa-result">
      <div class="qa-answer">{{ analysisStore.answer.answer }}</div>
      <div v-if="analysisStore.answer.evidences.length === 0" class="qa-no-evidence">
        未找到相关代码依据
      </div>
      <div v-for="(ev, i) in analysisStore.answer.evidences" :key="i" class="qa-evidence">
        <CodeBlock :file-path="ev.filePath" :start-line="ev.startLine" :end-line="ev.endLine" :code="ev.code" />
      </div>
    </div>
  </section>
</template>

<style scoped>
.qa-card {
  padding: 6px;
  display: flex;
  flex-direction: column;
  gap: 4px;
  background: var(--bg-sidebar);
  height: 100%;
}

.qa-header p {
  margin: 1px 0 0;
  font-size: 10px;
}

.qa-card textarea {
  flex: 0 0 auto;
  min-height: 60px;
  resize: none;
  background: var(--panel);
}

.qa-result {
  flex: 1;
  min-height: 0;
  overflow: auto;
  display: flex;
  flex-direction: column;
  gap: 6px;
}

.qa-answer {
  font-size: 12px;
  line-height: 1.5;
}

.qa-no-evidence {
  padding: 6px;
  border: 1px dashed var(--border);
  border-radius: var(--radius-sm);
  color: var(--text-muted);
  font-size: 11px;
}

.validation-message,
.qa-error {
  margin: 0;
  color: #efb7b0;
  font-size: 11px;
}
</style>
