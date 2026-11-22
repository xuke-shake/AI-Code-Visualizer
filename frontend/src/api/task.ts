import type { TaskItem } from '@/types'
import { requestData } from './http'

interface BackendTask {
  id: number
  project_id: number
  task_type: string
  status: string
  stage: string
  progress: number
  message: string | null
  result_json: Record<string, unknown> | null
  retry_of: number | null
  created_at: string
  finished_at: string | null
}

interface BackendTaskPage {
  items: BackendTask[]
  total: number
  page: number
  page_size: number
}

function toTaskItem(data: BackendTask): TaskItem {
  return {
    id: data.id,
    projectId: data.project_id,
    taskType: data.task_type,
    status: data.status,
    stage: data.stage,
    progress: data.progress,
    message: data.message,
    resultJson: data.result_json,
    retryOf: data.retry_of,
    createdAt: data.created_at,
    finishedAt: data.finished_at,
  }
}

export async function fetchTasksApi(params: { page?: number; pageSize?: number } = {}): Promise<{ list: TaskItem[]; total: number }> {
  const data = await requestData<BackendTaskPage>({
    url: '/api/tasks',
    method: 'get',
    params: {
      page: params.page || 1,
      page_size: params.pageSize || 50,
    },
  })

  return { list: data.items.map(toTaskItem), total: data.total }
}

export async function retryTaskApi(taskId: number): Promise<TaskItem> {
  const data = await requestData<BackendTask>({
    url: `/api/tasks/${taskId}/retry`,
    method: 'post',
  })

  return toTaskItem(data)
}
