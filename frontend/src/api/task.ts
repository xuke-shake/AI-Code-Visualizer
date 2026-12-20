
import type { TaskItem } from '@/types'
import { requestData } from './http'
import { fetchTaskApi, type BackendTaskSnapshot } from './project'

interface BackendTaskPage {
  items: BackendTaskSnapshot[]
  total: number
  page: number
  page_size: number
}

function toTaskItem(data: BackendTaskSnapshot): TaskItem {
  return {
    id: data.id,
    projectId: data.project_id,
    taskType: data.task_type,
    status: data.status,
    stage: data.stage ?? 'queued',
    progress: data.progress,
    message: data.message ?? null,
    resultJson: data.result_json ?? null,
    diagramId: data.diagram_id ?? data.result_json?.diagram_id ?? null,
    retryOf: data.retry_of ?? null,
    timeoutPending: data.timeout_pending === true,
    canRetry: data.can_retry === true,
    retryReason: data.retry_reason ?? null,
    createdAt: data.created_at,
    finishedAt: data.finished_at ?? null,
  }
}

export async function fetchTasksApi(params: { page?: number; pageSize?: number } = {}): Promise<{ list: TaskItem[]; total: number }> {
  const data = await requestData<BackendTaskPage>({
    url: '/api/tasks',
    method: 'get',
    params: { page: params.page ?? 1, page_size: params.pageSize ?? 50 },
  })
  return { list: data.items.map(toTaskItem), total: data.total }
}

export async function fetchTaskDetailApi(taskId: number, signal?: AbortSignal): Promise<TaskItem> {
  const id = String(taskId)
  return toTaskItem(await (signal ? fetchTaskApi(id, signal) : fetchTaskApi(id)))
}

export async function retryTaskApi(taskId: number): Promise<TaskItem> {
  const data = await requestData<BackendTaskSnapshot>({ url: '/api/tasks/' + taskId + '/retry', method: 'post' })
  return toTaskItem(data)
}

export const TASK_QUERY_RETRY_DELAYS = [1000, 2000, 4000] as const

export function trackTask(
  taskId: number,
  onSnapshot: (task: TaskItem) => void | Promise<void>,
  onError: (error: unknown, recovering: boolean) => void,
  retryDelays: readonly number[] = [],
): { stop: () => void; retry: () => void } {
  let stopped = false
  let paused = false
  let failures = 0
  let timer: number | undefined
  let request: AbortController | undefined

  async function read(): Promise<void> {
    if (stopped) return
    const controller = new AbortController()
    request = controller
    try {
      const task = await fetchTaskDetailApi(taskId, controller.signal)
      if (stopped) return
      if (task.id !== taskId) throw new Error('任务编号与请求不一致')
      await onSnapshot(task)
      failures = 0
      if (!stopped && (task.status === 'pending' || task.status === 'running')) {
        timer = window.setTimeout(read, 1000)
      }
    } catch (error) {
      if (stopped) return
      const delay = retryDelays[failures++]
      paused = delay === undefined
      onError(error, !paused)
      if (!stopped && delay !== undefined) timer = window.setTimeout(read, delay)
    } finally {
      if (request === controller) request = undefined
    }
  }

  void read()
  return {
    stop() {
      stopped = true
      window.clearTimeout(timer)
      request?.abort()
    },
    retry() {
      if (stopped || !paused) return
      paused = false
      failures = 0
      void read()
    },
  }
}
