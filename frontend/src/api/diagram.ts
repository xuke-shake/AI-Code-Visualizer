import type { DiagramDetail, DiagramNodeSource, DiagramType, ExportResult, GenerateDiagramPayload } from '@/types'
import type { GenerationMetadata, CallSite } from '@/types'
import { requestData } from './http'
import { API_BASE_URL, OPERATION_TIMEOUT_MS } from '@/utils/config'

type BackendDiagramType = 'flowchart' | 'sequence' | 'state' | 'architecture'

interface BackendAnalysisStart {
  task_id: number
  status: string
  diagram_id: number | null
  generation_mode?: string | null
  quality_status?: string | null
  reason?: string | null
}

interface BackendDiagram {
  id: number
  project_id: number
  creator_id: number
  title: string
  diagram_type: BackendDiagramType
  prompt?: string | null
  mermaid_code: string
  node_mapping_json?: Record<string, BackendNodeSource> | null
  version: number
  is_outdated: boolean
  created_at: string
  saved_at?: string | null
  code_version?: string | null
  analysis_task_id?: number | null
  versions?: Array<{ id: number; title: string; diagram_type: BackendDiagramType; version: number; saved_at: string }>
  generation_mode?: string | null
  quality_status?: string | null
  generation_reason?: string | null
}

interface BackendNodeSource {
  source_locations?: BackendNodeSource[]
  location_label?: string
  reference_line?: number
  reference_kind?: DiagramNodeSource['referenceKind']
  also_cited?: boolean
  evidence_role?: DiagramNodeSource['evidenceRole']
  guard_line?: number
  evidence_nodes?: string[]
  node_id?: string | null
  object_label?: string | null
  structure_from?: string[]
  calls_from?: Record<string, CallSite[]>
  line_ranges?: [number, number][]
  code_version?: string | null
  object_type?: string | null
  file_id?: number | string | null
  symbol_id?: number | string | null
  file_hash?: string | null
  file_path?: string | null
  start_line?: number | null
  end_line?: number | null
  code?: string | null
  unresolved?: boolean
  reason?: string
}

interface BackendExportOut {
  download_url: string
  object_key: string
  format: string
}

interface BackendShareOut {
  share_url: string
  share_token: string
  expires_at: string
}

function toBackendDiagramType(type: DiagramType): BackendDiagramType {
  if (type === 'sequenceDiagram') return 'sequence'
  if (type === 'stateDiagram') return 'state'
  if (type === 'classDiagram') return 'architecture'
  return 'flowchart'
}

function toFrontendDiagramType(type: BackendDiagramType): DiagramType {
  if (type === 'sequence') return 'sequenceDiagram'
  if (type === 'state') return 'stateDiagram'
  if (type === 'architecture') return 'classDiagram'
  return 'flowchart'
}

function toSource(key: string, value: BackendNodeSource, revision?: string | null): DiagramNodeSource {
  const verified = value.node_id === key && typeof value.object_label === 'string'
    && !value.unresolved && value.file_path != null && value.code_version != null
    && (revision == null || value.code_version === revision)
  return {
    nodeId: value.node_id ?? key,
    objectLabel: value.object_label,
    locationLabel: verified && typeof value.location_label === 'string' ? value.location_label.trim() : undefined,
    structureFrom: verified ? value.structure_from : undefined,
    callsFrom: verified && value.calls_from ? Object.keys(value.calls_from) : undefined,
    callSites: verified ? value.calls_from : undefined,
    lineRanges: verified ? value.line_ranges : undefined,
    referenceLine: verified ? value.reference_line : undefined,
    referenceKind: verified ? value.reference_kind : undefined,
    ...(verified && value.also_cited === true && { alsoCited: true }),
    ...(verified && value.evidence_role && { evidenceRole: value.evidence_role }),
    guardLine: verified ? value.guard_line : undefined,
    evidenceNodes: verified && Array.isArray(value.evidence_nodes) ? value.evidence_nodes : undefined,
    codeVersion: verified ? value.code_version : null,
    objectType: value.object_type ?? null,
    fileId: verified && value.file_id != null ? String(value.file_id) : null,
    symbolId: verified && value.symbol_id != null ? String(value.symbol_id) : null,
    fileHash: verified ? value.file_hash : null,
    filePath: verified ? value.file_path ?? null : null,
    startLine: verified ? value.start_line ?? null : null,
    endLine: verified ? value.end_line ?? null : null,
    code: verified ? value.code ?? '' : '',
    unresolved: !verified,
    reason: value.reason || (verified ? undefined : '该对象缺少可核对的源码依据，无法定位'),
  }
}

function isCitedLocation(item: DiagramNodeSource): boolean {
  const { startLine, endLine, referenceLine, code, filePath, fileHash } = item
  if (item.unresolved || !item.codeVersion || typeof filePath !== 'string' || !filePath.trim()
    || typeof fileHash !== 'string' || !fileHash.trim() || typeof code !== 'string'
    || ![startLine, endLine, referenceLine].every(Number.isSafeInteger)
    || startLine < 1 || referenceLine < startLine || referenceLine > endLine) return false
  const lines = code.split('\n')
  return lines.length === endLine - startLine + 1 && !!lines[referenceLine - startLine]?.trim()
}

function samePrimary(primary: BackendNodeSource, first: BackendNodeSource): boolean {
  return first && !first.unresolved && first.node_id === primary.node_id && first.object_label === primary.object_label
    && first.code_version === primary.code_version && first.file_path === primary.file_path && first.file_id === primary.file_id
    && first.file_hash === primary.file_hash && first.reference_line === primary.reference_line
    && first.start_line === primary.start_line && first.end_line === primary.end_line && first.code === primary.code
}

function toSourceMap(mapping: BackendDiagram['node_mapping_json'], revision?: string | null): DiagramDetail['sourceMap'] {
  return Object.fromEntries(Object.entries(mapping || {}).filter(([, value]) => value && typeof value === 'object').map(([key, value]) => {
    const primary = toSource(key, value, revision)
    const rows = value.source_locations
    if (Array.isArray(rows) && samePrimary(value, rows[0]) && isCitedLocation(primary)) {
      // 保留原主定位，过滤异节点、跨版本和同文件内容不一致的条目。
      const locations: DiagramNodeSource[] = [{ ...primary, locationLabel: primary.locationLabel || toSource(key, rows[0]).locationLabel }]
      for (const row of rows.slice(1, 8)) {
        if (!row || row.source_locations || row.object_label !== primary.objectLabel) continue
        const item = toSource(key, row, primary.codeVersion)
        if (!isCitedLocation(item)) continue
        if (locations.some((prev) => prev.filePath === item.filePath
          && (prev.fileHash !== item.fileHash || prev.referenceLine === item.referenceLine))) continue
        locations.push(item)
      }
      if (locations.length > 1) primary.sourceLocations = locations
    }
    return [key, primary]
  }))
}

function toDiagramDetail(data: BackendDiagram, generationMetadata?: GenerationMetadata): DiagramDetail {
  return {
    id: String(data.id),
    projectId: String(data.project_id),
    title: data.title,
    type: toFrontendDiagramType(data.diagram_type),
    mermaidCode: data.mermaid_code,
    version: data.version,
    outdated: data.is_outdated,
    updatedAt: data.saved_at ?? data.created_at,
    codeVersion: data.code_version,
    analysisTaskId: data.analysis_task_id ?? undefined,
    sourceMap: toSourceMap(data.node_mapping_json, data.code_version),
    versions: data.versions?.map((item) => ({
      id: String(item.id), title: item.title, type: toFrontendDiagramType(item.diagram_type),
      version: item.version, savedAt: item.saved_at,
    })),
    generationMetadata: generationMetadata ?? (
      data.generation_mode || data.quality_status || data.generation_reason
        ? {
            generationMode: data.generation_mode,
            qualityStatus: data.quality_status,
            reason: data.generation_reason,
          }
        : undefined
    ),
  }
}

function postAnalysis(projectId: string, payload: GenerateDiagramPayload, mode: 'sync' | 'async') {
  return requestData<BackendAnalysisStart>({
    url: '/api/projects/' + projectId + '/analysis',
    method: 'post',
    timeout: OPERATION_TIMEOUT_MS,
    data: {
      prompt: payload.instruction,
      diagram_type: toBackendDiagramType(payload.type),
      title: payload.instruction.slice(0, 40) || '源码流程图',
      ...(mode === 'async' ? { mode } : {}),
      ...(payload.functionId === undefined ? {} : {
        function_id: payload.functionId,
        source_revision: payload.sourceRevision,
      }),
      parameters: {
        selectedPaths: payload.selectedPaths,
        selectedFunction: payload.selectedFunction,
      },
    },
  })
}

export async function submitDiagramAnalysisApi(projectId: string, payload: GenerateDiagramPayload): Promise<number> {
  const start = await postAnalysis(projectId, payload, 'async')
  return start.task_id
}

export async function generateDiagramApi(projectId: string, payload: GenerateDiagramPayload): Promise<DiagramDetail> {
  const start = await postAnalysis(projectId, payload, 'sync')
  if (start.status !== 'success' || !start.diagram_id) {
    throw new Error('后端未返回 diagram_id')
  }

  const diagram = await fetchDiagramByIdApi(start.diagram_id, {
    generationMode: start.generation_mode,
    qualityStatus: start.quality_status,
    reason: start.reason,
  })
  return { ...diagram, analysisTaskId: start.task_id }
}

export async function fetchDiagramByIdApi(diagramId: number, generationMetadata?: GenerationMetadata): Promise<DiagramDetail> {
  const diagram = await requestData<BackendDiagram>({ url: '/api/diagrams/' + diagramId, method: 'get' })
  return toDiagramDetail(diagram, generationMetadata)
}

export async function fetchDiagramApi(projectId: string): Promise<DiagramDetail | null> {
  const diagram = await requestData<BackendDiagram | null>({
    url: `/api/projects/${projectId}/diagram`,
    method: 'get',
  })

  return diagram ? toDiagramDetail(diagram) : null
}

export async function fetchDiagramVersionApi(projectId: string, diagramId: string, version: number): Promise<DiagramDetail> {
  const data = await requestData<BackendDiagram>({
    url: '/api/projects/' + projectId + '/diagrams/' + diagramId + '/versions/' + version,
    method: 'get',
  })
  return toDiagramDetail(data)
}

export async function previewDiagramMappingApi(diagramId: string, baseVersion: number, code: string, signal: AbortSignal) {
  const mapping = await requestData<BackendDiagram['node_mapping_json']>({
    url: '/api/diagrams/' + diagramId + '/preview-mapping',
    method: 'post',
    data: { base_version: baseVersion, mermaid_code: code },
    signal,
  })
  return toSourceMap(mapping)
}

export async function saveDiagramApi(
  _projectId: string,
  diagramId: string,
  payload: Partial<DiagramDetail>,
): Promise<DiagramDetail> {
  const data = await requestData<BackendDiagram>({
    url: `/api/diagrams/${diagramId}`,
    method: 'patch',
    data: {
      title: payload.title,
      mermaid_code: payload.mermaidCode,
      base_version: payload.version,
    },
  })

  return toDiagramDetail(data)
}

export async function exportDiagramApi(
  _projectId: string,
  diagramId: string,
  type: string,
): Promise<ExportResult> {
  // 保留 Markdown API 的兼容入口；图片格式必须由当前成功渲染的前端画布导出。
  if (type !== 'markdown') {
    throw new Error(`后端不支持 ${type.toUpperCase()} 占位导出，请使用已渲染画布导出`)
  }

  const data = await requestData<BackendExportOut>({
    url: `/api/diagrams/${diagramId}/export`,
    method: 'post',
    data: {
      format: type,
    },
  })

  return {
    fileName: data.object_key.split('/').pop() || `diagram.${type}`,
    mimeType: 'text/plain',
    content: data.download_url,
  }
}

export async function shareDiagramApi(
  _projectId: string,
  diagramId: string,
): Promise<{ shareUrl: string }> {
  const data = await requestData<BackendShareOut>({
    url: `/api/diagrams/${diagramId}/share`,
    method: 'post',
    data: {
      expire_hours: 72,
    },
  })

  return {
    shareUrl: `${API_BASE_URL}${data.share_url}`,
  }
}

export function removeDiagramApi(projectId: string, id: string, version: number) {
  return requestData<{ id: number; deleted: boolean }>({
    method: 'delete', url: '/api/diagrams/' + id,
    params: { project_id: projectId, base_version: version },
  })
}
