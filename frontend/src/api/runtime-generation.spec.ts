import { beforeEach, describe, expect, it, vi } from 'vitest'
import { fetchDiagramVersionApi, generateDiagramApi, previewDiagramMappingApi } from './diagram'
import { createProjectApi, parseProjectApi, syncProjectApi } from './project'

const requestData = vi.hoisted(() => vi.fn())
vi.mock('./http', () => ({ requestData }))

describe('第一学期运行时接口契约', () => {
  beforeEach(() => requestData.mockReset())
  it('多处定位仅保留相同节点和版本的有效引用，并按文件和行去重', async () => {
    const primary = {
      node_id: 'A', object_label: '保存', file_hash: 'hash-a', file_path: 'Form.vue', code_version: 'v1',
      start_line: 5, end_line: 5, reference_line: 5, code: 'save()', unresolved: false,
    }
    const next = { ...primary, file_hash: 'hash-b', file_path: 'save.ts', code: 'post()' }
    const mapping = {
      A: { ...primary, source_locations: [
        { ...primary, location_label: '点击保存' }, { ...next, node_id: 'X' }, { ...next, code_version: 'stale' },
        { ...next, unresolved: true }, { ...next, file_hash: null }, { ...next, reference_line: 7 },
        { ...next, location_label: '提交内容' }, next,
      ] },
      B: { ...primary, node_id: 'B', unresolved: true, source_locations: [primary, next] },
    }
    requestData.mockResolvedValueOnce({ id: 4, project_id: 1, version: 1, code_version: 'v1', node_mapping_json: mapping })
    const { sourceMap } = await fetchDiagramVersionApi('1', '4', 1)
    expect(sourceMap.A.filePath).toBe('Form.vue')
    expect(sourceMap.A.sourceLocations?.map((row) => [row.filePath, row.locationLabel])).toEqual([
      ['Form.vue', '点击保存'], ['save.ts', '提交内容'],
    ])
    expect(sourceMap.B.sourceLocations).toBeUndefined()
    requestData.mockResolvedValueOnce({ A: { ...primary, source_locations: [
      primary, { ...next, object_label: '删除' }, { ...next, file_path: '' },
      { ...primary, reference_line: 6, start_line: 6, end_line: 6, file_hash: 'different' },
    ] } })
    const preview = await previewDiagramMappingApi('4', 1, 'flowchart TD\nA[保存]', new AbortController().signal)
    expect(preview.A.sourceLocations).toBeUndefined()
    expect(preview.A.code).toBe('save()')
    const extras = Array.from({ length: 10 }, (_, i) => ({ ...next, file_path: `save${i}.ts` }))
    requestData.mockResolvedValueOnce({
      A: { ...primary, source_locations: [primary, ...extras] },
      B: { ...primary, node_id: 'B', source_locations: [primary, { ...next, node_id: 'B' }] },
    })
    const limited = await previewDiagramMappingApi('4', 1, 'flowchart TD\nA[保存]', new AbortController().signal)
    expect(limited.A.sourceLocations).toHaveLength(8)
    expect(limited.B.sourceLocations).toBeUndefined()
  })

  it('长操作使用 180000ms 且不重复发送 scope', async () => {
    requestData
      .mockResolvedValueOnce({ task_id: 1, status: 'success', diagram_id: 2 })
      .mockResolvedValueOnce({ id: 2, project_id: 1, creator_id: 1, title: '图', diagram_type: 'flowchart', mermaid_code: 'flowchart TD\nA-->B', version: 1, is_outdated: false, created_at: '' })
    await generateDiagramApi('1', { instruction: '生成', type: 'flowchart', selectedPaths: ['x'.repeat(9000)] })
    expect(requestData.mock.calls[0][0]).toMatchObject({ timeout: 180000 })
    expect(requestData.mock.calls[0][0].data.scope).toBeUndefined()
    expect(requestData.mock.calls[0][0].data.parameters.selectedPaths[0]).toHaveLength(9000)
  })

  it('解析和同步也使用长操作超时', async () => {
    requestData.mockResolvedValue({ task_id: 1, status: 'pending', progress: 0 })
    await parseProjectApi('1')
    await syncProjectApi('1')
    expect(requestData.mock.calls.at(-2)?.[0]).toMatchObject({ timeout: 180000 })
    expect(requestData.mock.calls.at(-1)?.[0]).toMatchObject({ timeout: 180000 })
  })

  it('项目创建上传链路保留长操作超时', async () => {
    const file = new File(['zip'], 'demo.zip', { type: 'application/zip' })
    requestData.mockResolvedValueOnce({ upload_id: 3 }).mockResolvedValueOnce({ project: { id: 1, owner_id: 1, name: 'p', source_type: 'zip', status: 'created', file_count: 0, created_at: '', updated_at: '' }, task_id: null })
    await createProjectApi({ name: 'p', sourceType: 'zip', zipFile: file })
    expect(requestData.mock.calls[0][0]).toMatchObject({ timeout: 180000 })
    expect(requestData.mock.calls[1][0]).toMatchObject({ timeout: 180000 })
  })
})
