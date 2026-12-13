import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { extractClickTarget, resolveNodeSource } from './diagramClick'
import { applyFlowchartHighlight, clearFlowchartHighlight } from './flowHighlight'
import * as http from '@/api/http'
import { useDiagramStore } from '@/stores/diagramStore'

describe('张启伦任务验收：四类图点击、步骤高亮与历史图切换', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    window.localStorage.clear()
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
        <path class="flowchart-link" id="L_File_auth_Sym_validate_0"></path>
      </svg>
    `
    const svg = host.querySelector('svg') as SVGElement

    // 确定步骤高亮
    const ok = applyFlowchartHighlight(svg, [
      { id: 'File_auth', label: 'auth.py', certain: true },
      { id: 'Sym_validate', label: 'function: validate', certain: true },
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

  it('3. 切换历史版本后完整恢复该版本代码与映射，不混淆最新版', async () => {
    const store = useDiagramStore()
    store.resetForProject('1')
    const request = vi.spyOn(http, 'requestData')
    try {
      const latest = {
        id: 2, project_id: 1, title: '架构图', diagram_type: 'architecture',
        mermaid_code: 'classDiagram\nclass Outer', version: 1, is_outdated: false,
        created_at: '2026-12-06T06:36:00Z', node_mapping_json: {},
      }
      const previous = {
        ...latest, id: 1, title: '流程图', diagram_type: 'flowchart',
        mermaid_code: 'flowchart TD\nA-->B', created_at: '2026-12-06T06:30:00Z',
        node_mapping_json: {
          A: { node_id: 'A', code_version: 'v3:old', file_path: 'auth.py', start_line: 1, end_line: 2, code: 'def validate(): pass' },
        },
      }
      request.mockResolvedValueOnce(latest).mockResolvedValueOnce([latest, previous]).mockResolvedValueOnce(previous)
      await store.fetchDiagram('1')
      await store.fetchHistory('1')
      expect(store.currentDiagram?.id).toBe('2')
      await store.loadHistoryItem('1', store.history[1].id)
      expect(request).toHaveBeenLastCalledWith(expect.objectContaining({ url: '/api/diagrams/1' }))
      expect(store.currentDiagram?.id).toBe('1')
      expect(store.currentDiagram?.id).not.toBe(store.history[0].id)
      expect(store.editorContent).toBe('flowchart TD\nA-->B')
      store.selectNode('A')
      expect(store.selectedSource?.codeVersion).toBe('v3:old')
      expect(store.selectedSource?.code).toBe('def validate(): pass')
    } finally {
      request.mockRestore()
    }
  })
})
