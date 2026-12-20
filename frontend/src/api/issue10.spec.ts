import { describe, it, expect, vi } from 'vitest'
import type { InternalAxiosRequestConfig } from 'axios'
import { mockAdapter } from './mock'
import { askProjectApi, fetchQuestionApi, fetchQuestionHistoryApi } from './qa'
import { removeDiagramApi } from './diagram'

const request = vi.hoisted(() => vi.fn())
vi.mock('./http', () => ({ requestData: request }))

describe('主项目问答与图表契约', () => {
  it('提交函数和版本并保留真实引用位置、列表及详情', async () => {
    const signal = new AbortController().signal
    const scope = { id: 5, sourceRevision: 'index', name: 'fn', filePath: 'x.py', startLine: 2, endLine: 3 }
    const value = { id: 8, evidence: [{ file: 'x.py', content: 'def fn():', start_line: 2, end_line: 2 }] }
    request.mockResolvedValueOnce(value).mockResolvedValueOnce([value]).mockResolvedValueOnce(value)
    expect(await askProjectApi('2', '定义在哪里', signal, scope)).toEqual(value)
    expect(request).toHaveBeenCalledWith({ url: '/api/projects/2/questions', method: 'post', signal,
      data: { question: '定义在哪里', function_id: 5, source_revision: 'index' } })
    expect(await fetchQuestionHistoryApi('2', signal)).toEqual([value])
    expect(await fetchQuestionApi(8, signal)).toEqual(value)
    expect(request).toHaveBeenLastCalledWith({ url: '/api/questions/8', method: 'get', signal })
  })
  it('删除时同时提交项目和保存版本', async () => {
    await removeDiagramApi('10', '20', 4)
    expect(request).toHaveBeenLastCalledWith({ method: 'delete', url: '/api/diagrams/20',
      params: { project_id: '10', base_version: 4 } })
  })
  it('模拟接口按项目校验并支持索引定位和拒答', async () => {
    const call = async (url: string, data?: object) => (await mockAdapter({
      url, method: data ? 'post' : 'get', data, headers: { Authorization: 'Bearer mock-token-1' },
    } as InternalAxiosRequestConfig)).data
    const path = '/api/projects/10/questions'
    const fn = (await call('/api/projects/10/functions')).data[0]
    const res = (await call(path, { question: '所选函数定义在哪里？', function_id: fn.id, source_revision: fn.source_revision })).data
    expect(res.evidence[0]).toMatchObject({ file: fn.file_path, start_line: fn.start_line, revision: fn.source_revision })
    expect((await call('/api/questions/' + res.id)).data).toEqual(res)
    expect((await call(path, { question: '当前线上有多少用户？' })).data.status).toBe('insufficient_evidence')
    expect((await call('/api/projects/999/questions')).code).not.toBe(0)
  })
})
