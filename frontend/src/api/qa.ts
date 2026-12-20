import { requestData } from './http'

type QuestionStatus = 'answered' | 'insufficient_evidence' | 'failed'

import type { IndexedFunction } from '@/types'

export interface Evidence {
  id?: number
  file: string
  start_line: number
  end_line: number
  content: string
  symbol: string | null
  revision?: string
}

export interface QuestionRecord {
  function_id?: number | null
  inference?: { mode: string; branch_check?: string; completed?: boolean }
  id: number
  project_id: number
  question: string
  answer: string
  status: QuestionStatus
  reason: string | null
  source_revision: string | null
  evidence: Evidence[]
  created_at: string
}

export function askProjectApi(
  projectId: string, question: string, signal: AbortSignal, scope?: IndexedFunction | null,
): Promise<QuestionRecord> {
  const data = scope ? { question, function_id: scope.id, source_revision: scope.sourceRevision } : { question }
  return requestData({ url: '/api/projects/' + projectId + '/questions', method: 'post', data, signal })
}

export function fetchQuestionHistoryApi(projectId: string, signal: AbortSignal): Promise<QuestionRecord[]> {
  return requestData({ url: '/api/projects/' + projectId + '/questions', method: 'get', signal })
}

export function fetchQuestionApi(recordId: number, signal: AbortSignal): Promise<QuestionRecord> {
  return requestData({ url: '/api/questions/' + recordId, method: 'get', signal })
}
