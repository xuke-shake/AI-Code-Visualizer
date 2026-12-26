import { requestData } from './http'
import { supportsTestScenarios } from '@/utils/functionIdentity'
import type { DiagramVersionSummary, IndexedFunction, FunctionItem } from '@/types'

export async function fetchFunctionsApi(projectId: string): Promise<IndexedFunction[]> {
  const items = await requestData<Array<{
    id: number
    name: string
    qualified_name?: string | null
    file_path: string
    start_line: number
    end_line: number
    source_revision: string
    accessor?: string
    hash?: string
  }>>({ url: '/api/projects/' + projectId + '/functions', method: 'get' })
  return items.map((item) => ({
    id: item.id, name: item.qualified_name || item.name, filePath: item.file_path,
    startLine: item.start_line, endLine: item.end_line, sourceRevision: item.source_revision,
    accessor: item.accessor, hash: item.hash,
  }))
}

export function scenarioFunction(item: IndexedFunction): FunctionItem {
  return { ...item, id: String(item.id), version: item.sourceRevision }
}

export async function fetchScenarioFunctions(projectId: string) {
  return (await fetchFunctionsApi(projectId)).filter((fn) => supportsTestScenarios(fn.filePath)).map(scenarioFunction)
}

export async function fetchDiagramVersionsApi(projectId: string): Promise<DiagramVersionSummary[]> {
  const items = await requestData<Array<{
    id: number
    title: string
    diagram_type: 'flowchart' | 'sequence' | 'state' | 'architecture'
    version: number
    saved_at: string
  }>>({ url: '/api/projects/' + projectId + '/diagram-versions', method: 'get' })
  const types = { flowchart: 'flowchart', sequence: 'sequenceDiagram', state: 'stateDiagram', architecture: 'classDiagram' } as const
  return items.map((item) => ({
    id: String(item.id), title: item.title, type: types[item.diagram_type],
    version: item.version, savedAt: item.saved_at,
  }))
}
