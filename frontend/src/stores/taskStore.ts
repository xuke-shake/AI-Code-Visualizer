import { ref } from 'vue'
import { defineStore } from 'pinia'
import type { SocketStatus, TaskProgressEvent, TaskQueryStatus } from '@/types'
import { createTaskStream } from '@/api/mock'
import { fetchTaskApi } from '@/api/project'
import { ENABLE_MOCK } from '@/utils/config'

export const useTaskStore = defineStore('task', () => {
  let unsubscribe: null | (() => void) = null
  let activeProjectId: string | null = null
  let connectionRevision = 0
  let snapshotSequence = 0
  let currentSnapshotSequence = 0
  const taskRequests = new Map<number, number>()
  const currentTask = ref<TaskProgressEvent | null>(null)
  const taskHistory = ref<TaskProgressEvent[]>([])
  const socketStatus = ref<SocketStatus>('idle')

  function connect(projectId: string): void {
    disconnect()
    activeProjectId = projectId
    const revision = connectionRevision
    socketStatus.value = 'connecting'

    if (ENABLE_MOCK) {
      unsubscribe = createTaskStream(
        projectId,
        (payload) => {
          if (revision !== connectionRevision || activeProjectId !== projectId || payload.projectId !== projectId) return
          // Diagram progress is read by task ID so its selection rules also apply in Mock.
          if (payload.type !== 'diagram') storeProgress(payload)
        },
        (status) => {
          if (revision !== connectionRevision || activeProjectId !== projectId) return
          socketStatus.value = status as SocketStatus
        },
      )
      return
    }

    // 真实任务通过各自的任务编号查询。事件接口只提供一次快照。
    socketStatus.value = 'disconnected'
    unsubscribe = null
  }

  function disconnect(): void {
    connectionRevision += 1
    snapshotSequence += 1
    taskRequests.clear()
    activeProjectId = null
    unsubscribe?.()
    unsubscribe = null
    socketStatus.value = 'disconnected'
  }

  function storeProgress(event: TaskProgressEvent, showCurrent = true): void {
    if (showCurrent) currentTask.value = event
    taskHistory.value = [event, ...taskHistory.value.filter((item) =>
      item.projectId !== event.projectId || item.taskId !== event.taskId,
    )].slice(0, 12)
  }

  function record(
    projectId: string, taskId: number, type: TaskProgressEvent['type'], status: string,
    progress: number, message: string, diagnostics: TaskProgressEvent['diagnostics'] = [], showCurrent = true,
  ): void {
    if (activeProjectId !== projectId) return
    const normalized: TaskProgressEvent = {
      projectId,
      taskId: String(taskId),
      type,
      progress,
      status: status === 'failed' ? 'error' : status === 'success' ? 'success' : status === 'pending' ? 'pending' : 'running',
      message,
      updatedAt: new Date().toISOString(),
      diagnostics,
    }
    storeProgress(normalized, showCurrent)
  }

  function setQueryStatus(projectId: string, taskId: number, queryStatus: TaskQueryStatus, showCurrent: boolean): void {
    if (activeProjectId !== projectId) return
    const task = taskHistory.value.find((item) => item.projectId === projectId && item.taskId === String(taskId))
    if (task) storeProgress({ ...task, queryStatus }, showCurrent)
  }

  async function loadTask(
    projectId: string, taskId: number, type: TaskProgressEvent['type'], canApply = () => true,
  ): Promise<void> {
    if (ENABLE_MOCK) return
    const revision = connectionRevision
    const sequence = ++snapshotSequence
    if (canApply()) currentSnapshotSequence = sequence
    taskRequests.set(taskId, sequence)
    const isLatestForTask = () => revision === connectionRevision && activeProjectId === projectId
      && taskRequests.get(taskId) === sequence
    const showCurrent = () => sequence === currentSnapshotSequence && canApply()
    try {
      const task = await fetchTaskApi(String(taskId))
      if (!isLatestForTask() || projectId !== task.project_id.toString() || task.id !== taskId) return
      record(projectId, task.id, type, task.status, task.progress, task.message || '', task.result_json?.diagnostics, showCurrent())
    } catch {
      if (isLatestForTask() && showCurrent()) socketStatus.value = 'error'
    } finally {
      if (isLatestForTask()) taskRequests.delete(taskId)
    }
  }

  function reset(): void {
    disconnect()
    currentTask.value = null
    taskHistory.value = []
    socketStatus.value = 'idle'
  }

  return {
    currentTask,
    taskHistory,
    socketStatus,
    connect,
    record,
    setQueryStatus,
    loadTask,
    disconnect,
    reset,
  }
})
