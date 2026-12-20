import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { extractClickTarget, resolveNodeSource } from './diagramClick'
import { applyFlowchartHighlight, clearFlowchartHighlight } from './flowHighlight'
import { useDiagramStore } from '@/stores/diagramStore'
import { fetchDiagramApi, fetchDiagramVersionApi, saveDiagramApi } from '@/api/diagram'
import type { DiagramDetail } from '@/types'

vi.mock('@/api/diagram', () => ({
  fetchDiagramApi: vi.fn(),
  fetchDiagramVersionApi: vi.fn(),
  saveDiagramApi: vi.fn(),
}))

function deferred<T>() {
  let resolve!: (data: T) => void
  const promise = new Promise<T>((done) => { resolve = done })
  return { promise, resolve }
}

describe('张启伦任务验收：四类图点击、步骤高亮与历史图切换', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    vi.resetAllMocks()
  })

  it('1. 流程图/时序图/状态图/架构类图点击均能提取正确标识与源码位置', () => {
    const sourceMap = {
      Sym_validate: { nodeId: 'Sym_validate', codeVersion: 'upload:1:v3:abc', filePath: 'auth.py', startLine: 1, endLine: 2, code: 'def validate(): pass', unresolved: false },
      File_auth: { nodeId: 'File_auth', codeVersion: 'upload:1:v3:abc', filePath: 'auth.py', startLine: 1, endLine: 2, code: 'def validate(): pass', unresolved: false },
      Cls_Outer: { nodeId: 'Cls_Outer', codeVersion: 'upload:1:v3:abc', filePath: 'main.py', startLine: 12, endLine: 18, code: 'class Outer: ...', unresolved: false },
      'Cls_Outer+outer': { nodeId: 'Sym_outer', codeVersion: 'upload:1:v3:abc', filePath: 'main.py', startLine: 17, endLine: 18, code: 'def outer(self): return True', unresolved: false },
      Parsed: { nodeId: 'Parsed', codeVersion: null, filePath: null, startLine: null, endLine: null, code: '', unresolved: true, reason: '解析状态节点不对应单个源码位置' },
    }

    const host = document.createElement('div')
    host.innerHTML = `
      <svg>
        <g class="node" id="flowchart-Sym_validate-1"><text>function: validate</text></g>
        <g><rect class="actor" name="File_auth"></rect><text class="actor">auth.py</text></g>
        <g class="statediagram-state" id="state-Parsed-0"><text>源码已解析</text></g>
        <g class="node" id="classId-Cls_Outer-0"><text>Outer (main.py)</text><text class="method-line">+outer()</text></g>
      </svg>
    `

    // 流程图
    const flowPayload = extractClickTarget(host.querySelector('#flowchart-Sym_validate-1 text'))
    const flowSource = resolveNodeSource(sourceMap, flowPayload!.label, flowPayload!.candidates)
    expect(flowSource?.filePath).toBe('auth.py')
    expect(flowSource?.codeVersion).toBe('upload:1:v3:abc')

    // 时序图
    const seqPayload = extractClickTarget(host.querySelector('text.actor'))
    const seqSource = resolveNodeSource(sourceMap, seqPayload!.label, seqPayload!.candidates)
    expect(seqSource?.filePath).toBe('auth.py')

    // 状态图无依据抽象节点
    const statePayload = extractClickTarget(host.querySelector('#state-Parsed-0 text'))
    const stateSource = resolveNodeSource(sourceMap, statePayload!.label, statePayload!.candidates)
    expect(stateSource?.unresolved).toBe(true)

    // 架构类图点击具体方法
    const methodPayload = extractClickTarget(host.querySelector('.method-line'))
    const methodSource = resolveNodeSource(sourceMap, methodPayload!.label, methodPayload!.candidates)
    expect(methodSource?.startLine).toBe(17)
    expect(methodSource?.endLine).toBe(18)
  })

  it('2. 流程图仅高亮确定步骤与确定路径，清除彻底，未知关联绝不画成确定路径', () => {
    const host = document.createElement('div')
    host.innerHTML = `
      <svg>
        <g class="node" data-id="File_auth" id="flowchart-File_auth-1"><text>auth.py</text></g>
        <g class="node" data-id="Sym_validate" id="flowchart-Sym_validate-2"><text>function: validate</text></g>
        <path class="flowchart-link" data-edge="true" data-id="L_File_auth_Sym_validate_0"></path>
        <path class="flowchart-link" data-edge="true" data-id="L_Sym_validate_File_auth_0"></path>
      </svg>
    `
    const svg = host.querySelector('svg') as SVGElement

    // 确定步骤高亮
    const ok = applyFlowchartHighlight(svg, [
      { id: 'File_auth', label: 'auth.py', certain: true },
      { id: 'Sym_validate', label: 'function: validate', certain: true, structureFrom: ['File_auth'] },
    ], 'flowchart')
    expect(ok.matchedIds).toEqual(['File_auth', 'Sym_validate'])
    expect(svg.querySelectorAll('.step-highlighted').length).toBe(2)
    expect(svg.querySelectorAll('.step-highlight-edge').length).toBe(1)

    // 清除高亮
    clearFlowchartHighlight(svg)
    expect(svg.querySelectorAll('.step-highlighted').length).toBe(0)
    expect(svg.querySelectorAll('.step-highlight-edge').length).toBe(0)

    // 含未知/不确定关联时，绝不画成确定路径
    const uncertain = applyFlowchartHighlight(svg, [
      { id: 'File_auth', label: 'auth.py', certain: true },
      { id: 'Unknown_Step', label: '未知动态调用', certain: false },
    ], 'flowchart')
    expect(uncertain.ignoredUncertain).toEqual(['未知动态调用'])
    expect(svg.querySelectorAll('.step-highlight-edge').length).toBe(0)
  })

  it('3. 历史读取中，较晚返回的旧选择不能覆盖画布、源码或导出目标', async () => {
    const store = useDiagramStore()
    const older: DiagramDetail = {
      id: '1', projectId: '1', title: '流程图', type: 'flowchart',
      mermaidCode: 'flowchart TD\nA-->B', version: 1, outdated: false, updatedAt: '',
      sourceMap: {
        A: { nodeId: 'A', codeVersion: 'v3:old', filePath: 'auth.py', startLine: 1, endLine: 2, code: 'def validate(): pass' },
      },
    }
    const latest = {
      ...older, mermaidCode: 'flowchart TD\nA-->C', version: 2, sourceMap: {},
      versions: [{ id: '1', title: '流程图', type: 'flowchart' as const, version: 1, savedAt: '' }],
    }
    vi.mocked(fetchDiagramApi).mockResolvedValue(latest)
    await store.fetchDiagram('1')
    const oldRequest = deferred<DiagramDetail>()
    vi.mocked(fetchDiagramVersionApi).mockReturnValueOnce(oldRequest.promise).mockResolvedValueOnce(latest)
    const first = store.selectHistoryVersion('1:v1')
    const last = store.selectHistoryVersion('1:v2')
    await last
    oldRequest.resolve(older)
    expect(await first).toBe(false)
    expect(store.selectedHistoryKey).toBe('1:v2')
    expect(store.editorContent).toBe(latest.mermaidCode)

    vi.mocked(fetchDiagramVersionApi).mockResolvedValueOnce(older)
    expect(await store.selectHistoryVersion('1:v1')).toBe(true)
    await store.refreshDiagram('1')
    expect(store.isViewingHistory).toBe(true)
    expect(store.editorContent).toBe(older.mermaidCode)
    store.selectObject({ label: 'validate', nodeId: 'A', candidates: ['A'] })
    expect(store.selectedSource?.codeVersion).toBe('v3:old')
    store.setEditorContent('flowchart TD\nX-->Y')
    expect(store.editorContent).toBe(older.mermaidCode)
    await expect(store.saveDiagram('1')).rejects.toThrow('只读')
    expect(saveDiagramApi).not.toHaveBeenCalled()
  })

  it('4. 未知 ID 和重复名称不能使用上一个对象或同名对象的源码', () => {
    const sourceMap = {
      Actual: { nodeId: 'Actual', filePath: 'auth.py', startLine: 1, endLine: 2, code: 'def validate(): pass' },
      'function: validate': { nodeId: 'Actual', filePath: 'auth.py', startLine: 1, endLine: 2, code: 'def validate(): pass' },
    }
    expect(resolveNodeSource(sourceMap, 'function: validate', ['Other'])).toBeNull()
    expect(resolveNodeSource(sourceMap, 'function: validate')).toBeNull()
  })

  it('records a committed save after entering history without replacing that view', async () => {
    const base: DiagramDetail = {
      id: 'd', projectId: '1', title: '版本图', type: 'flowchart', version: 1,
      mermaidCode: 'flowchart TD\nA-->V1', sourceMap: {}, outdated: false, updatedAt: '',
    }
    const current = {
      ...base, version: 2, mermaidCode: 'flowchart TD\nA-->V2',
      versions: [{ id: base.id, title: base.title, type: base.type, version: 1, savedAt: '' }],
    }
    const saved = { ...base, version: 3, mermaidCode: 'flowchart TD\nA-->V3' }
    const response = deferred<DiagramDetail>()
    vi.mocked(fetchDiagramApi).mockResolvedValue(current)
    vi.mocked(saveDiagramApi).mockReturnValue(response.promise)
    vi.mocked(fetchDiagramVersionApi).mockResolvedValueOnce(base).mockResolvedValueOnce(current).mockResolvedValueOnce(saved)
    const store = useDiagramStore()
    await store.fetchDiagram('1')
    store.setEditorContent(saved.mermaidCode)
    const saving = store.saveDiagram('1')

    expect(await store.selectHistoryVersion('d:v1', true)).toBe(true)
    response.resolve(saved)
    await saving
    expect(store.latestHistoryKey).toBe('d:v3')
    expect(store.historyList.map((item) => item.historyKey)).toEqual(['d:v3', 'd:v2', 'd:v1'])
    expect(store.editorContent).toBe(base.mermaidCode)
    expect(store.isViewingHistory).toBe(true)
    await store.selectHistoryVersion('d:v2')
    expect(store.isViewingHistory).toBe(true)
    await store.selectHistoryVersion('d:v3')
    expect(store.editorContent).toBe(saved.mermaidCode)
    expect(store.isViewingHistory).toBe(false)
  })

  it('ignores a save response from a previous project visit', async () => {
    const base: DiagramDetail = {
      id: 'd', projectId: '1', title: '版本图', type: 'flowchart', version: 2,
      mermaidCode: 'flowchart TD\nA-->V2', sourceMap: {}, outdated: false, updatedAt: '',
    }
    const saved = { ...base, version: 3, mermaidCode: 'flowchart TD\nA-->V3' }
    const response = deferred<DiagramDetail>()
    vi.mocked(fetchDiagramApi).mockResolvedValue(base)
    vi.mocked(saveDiagramApi).mockReturnValue(response.promise)
    const store = useDiagramStore()
    await store.fetchDiagram('1')
    store.setEditorContent(saved.mermaidCode)
    const saving = store.saveDiagram('1')
    store.resetForProject('2')
    await store.fetchDiagram('1')
    response.resolve(saved)
    await saving
    expect(store.latestHistoryKey).toBe('d:v2')
    expect(store.editorContent).toBe(base.mermaidCode)
    expect(store.historyList).toHaveLength(1)
  })

})
