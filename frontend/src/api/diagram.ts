import type { DiagramDetail, DiagramHistoryItem, DiagramType, ExportResult, GenerateDiagramPayload } from '@/types'
import type { GenerationMetadata } from '@/types'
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
  generation_mode?: string | null
  quality_status?: string | null
  generation_reason?: string | null
}

interface BackendNodeSource {
  node_id?: string | null
  code_version?: string | null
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

function toDiagramDetail(data: BackendDiagram, generationMetadata?: GenerationMetadata): DiagramDetail {
  const sourceMap: DiagramDetail['sourceMap'] = {}

  Object.entries(data.node_mapping_json || {}).forEach(([label, value]) => {
    sourceMap[label] = {
      nodeId: value.node_id ?? label,
      codeVersion: value.code_version ?? value.file_hash ?? null,
      fileId: value.file_id == null ? null : String(value.file_id),
      symbolId: value.symbol_id == null ? null : String(value.symbol_id),
      fileHash: value.file_hash ?? null,
      filePath: value.file_path ?? null,
      startLine: value.start_line ?? null,
      endLine: value.end_line ?? null,
      code: value.code ?? '',
      unresolved: value.unresolved === true || value.file_path == null,
      reason: value.reason,
    }
  })

  return {
    id: String(data.id),
    projectId: String(data.project_id),
    title: data.title,
    type: toFrontendDiagramType(data.diagram_type),
    mermaidCode: data.mermaid_code,
    version: data.version,
    outdated: data.is_outdated,
    updatedAt: data.created_at,
    sourceMap,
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

export async function generateDiagramApi(
  projectId: string,
  payload: GenerateDiagramPayload,
): Promise<DiagramDetail> {
  const start = await requestData<BackendAnalysisStart>({
    url: `/api/projects/${projectId}/analysis`,
    method: 'post',
    timeout: OPERATION_TIMEOUT_MS,
    data: {
      prompt: payload.instruction,
      diagram_type: toBackendDiagramType(payload.type),
      title: payload.instruction.slice(0, 40) || '源码流程图',
      parameters: {
        selectedPaths: payload.selectedPaths,
      },
    },
  })

  if (start.status !== 'success' || !start.diagram_id) {
    throw new Error('后端未返回 diagram_id')
  }

  const diagram = await requestData<BackendDiagram>({
    url: `/api/diagrams/${start.diagram_id}`,
    method: 'get',
  })

  return { ...toDiagramDetail(diagram, {
    generationMode: start.generation_mode,
    qualityStatus: start.quality_status,
    reason: start.reason,
  }), analysisTaskId: start.task_id }
}

export async function fetchDiagramApi(projectId: string): Promise<DiagramDetail | null> {
  const diagram = await requestData<BackendDiagram | null>({
    url: `/api/projects/${projectId}/diagram`,
    method: 'get',
  })

  return diagram ? toDiagramDetail(diagram) : null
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
      // 后端始终以数据库中的图类型为准；此字段仅保留兼容，不作为校验依据。
    },
  })

  return toDiagramDetail(data)
}

export async function renameDiagramApi(diagramId: string, title: string): Promise<DiagramDetail> {
  const data = await requestData<BackendDiagram>({
    url: `/api/diagrams/${diagramId}`,
    method: 'patch',
    data: { title },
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

interface BackendDiagramHistoryItem {
  id: number
  title: string
  diagram_type: BackendDiagramType
  version: number
  is_outdated: boolean
  created_at: string
}

export async function fetchDiagramHistoryApi(projectId: string): Promise<DiagramHistoryItem[]> {
  const data = await requestData<BackendDiagramHistoryItem[]>({
    url: `/api/projects/${projectId}/diagrams`,
    method: 'get',
  })

  return (data ?? []).map((item) => ({
    id: String(item.id),
    title: item.title,
    type: toFrontendDiagramType(item.diagram_type),
    version: item.version,
    outdated: item.is_outdated,
    updatedAt: item.created_at,
  }))
}

export async function fetchDiagramByIdApi(diagramId: string): Promise<DiagramDetail> {
  const data = await requestData<BackendDiagram>({
    url: `/api/diagrams/${diagramId}`,
    method: 'get',
  })

  return toDiagramDetail(data)
}

export async function deleteDiagramApi(diagramId: string): Promise<void> {
  await requestData<{ deleted: boolean }>({
    url: `/api/diagrams/${diagramId}`,
    method: 'delete',
  })
}
