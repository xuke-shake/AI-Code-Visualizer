import { ref } from 'vue'
import { defineStore } from 'pinia'
import { askQuestionApi, fetchFunctionsApi } from '@/api/analysis'
import type { FunctionItem, QaAnswer } from '@/types'


export const useAnalysisStore = defineStore('analysis', () => {
  const functions = ref<FunctionItem[]>([])
  const selectedFunctionId = ref<string | null>(null)
  const loading = ref(false)
  const error = ref('')
  // add：问答状态
  const answer = ref<QaAnswer | null>(null)
  const asking = ref(false)
  const askError = ref('')


  // 内部判断用，非响应式（参考 diagramStore 的写法）
  let activeProjectId = ''
  let requestSequence = 0

  function isCurrent(projectId: string, sequence: number): boolean {
    return activeProjectId === projectId && requestSequence === sequence
  }

  function resetForProject(projectId: string): void {
    activeProjectId = projectId
    functions.value = []
    selectedFunctionId.value = null
    error.value = ''
    loading.value = false
    answer.value = null
    asking.value = false
    askError.value = ''

  }

  async function fetchFunctions(projectId: string): Promise<void> {
    if (activeProjectId !== projectId) resetForProject(projectId)
    const sequence = ++requestSequence
    loading.value = true
    error.value = ''
    try {
      const data = await fetchFunctionsApi(projectId)
      if (!isCurrent(projectId, sequence)) return
      functions.value = data
      // 默认选中第一个函数，减少用户一步操作
      selectedFunctionId.value = data.length ? data[0].id : null
    } catch (cause) {
      if (isCurrent(projectId, sequence)) error.value = cause instanceof Error ? cause.message : '函数列表加载失败'
    } finally {
      if (isCurrent(projectId, sequence)) loading.value = false
    }
  }

  function selectFunction(id: string): void {
    selectedFunctionId.value = id
    answer.value = null   // 切换函数后旧回答失效
    askError.value = ''
  }
  async function askQuestion(projectId: string, question: string): Promise<void> {
    const sequence = ++requestSequence
    asking.value = true
    askError.value = ''
    try {
      const data = await askQuestionApi({
        projectId,
        question,
        functionId: selectedFunctionId.value,
      })
      if (!isCurrent(projectId, sequence)) return
      answer.value = data
    } catch (cause) {
      if (isCurrent(projectId, sequence)) askError.value = cause instanceof Error ? cause.message : '问答失败'
    } finally {
      if (isCurrent(projectId, sequence)) asking.value = false
    }
  }

  function reset(): void {
    activeProjectId = ''
    functions.value = []
    selectedFunctionId.value = null
    error.value = ''
    loading.value = false
  }

    return { functions, selectedFunctionId, loading, error, answer, asking, askError, fetchFunctions, selectFunction, askQuestion, resetForProject, reset }
})
