import type { FunctionItem, QaAnswer } from '@/types'
import { requestData } from './http'

// 后端返回的是 snake_case，前端转成 camelCase
interface BackendFunctionItem {
  id: number | string
  name: string
  file_path: string
  start_line: number
}

export async function fetchFunctionsApi(projectId: string): Promise<FunctionItem[]> {
  const data = await requestData<BackendFunctionItem[]>({
    url: `/api/projects/${projectId}/functions`,
    method: 'get',
  })

  return (data ?? []).map((item) => ({
    id: String(item.id),
    name: item.name,
    filePath: item.file_path,
    startLine: item.start_line,
  }))
}

// 后端问答返回（snake_case）
interface BackendQaEvidence {
  file_path: string
  start_line: number
  end_line: number
  code: string
}

interface BackendQaAnswer {
  question: string
  answer: string
  evidences: BackendQaEvidence[]
}

export async function askQuestionApi(params: {
  projectId: string
  question: string
  functionId: string | null
}): Promise<QaAnswer> {
  const data = await requestData<BackendQaAnswer>({
    url: `/api/projects/${params.projectId}/ask`,
    method: 'post',
    data: {
      question: params.question,
      function_id: params.functionId,
    },
  })

  return {
    question: data.question,
    answer: data.answer,
    evidences: (data.evidences ?? []).map((e) => ({
      filePath: e.file_path,
      startLine: e.start_line,
      endLine: e.end_line,
      code: e.code,
    })),
  }
}

