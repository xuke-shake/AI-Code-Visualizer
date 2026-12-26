export type UserRole = 'user' | 'admin'
export type ProjectSourceType = 'git' | 'zip'
export type ProjectStatus = 'idle' | 'parsing' | 'ready' | 'outdated' | 'error'
export type DiagramType = 'flowchart' | 'sequenceDiagram' | 'stateDiagram' | 'classDiagram'
export type TaskStatus = 'pending' | 'running' | 'success' | 'error'
export type SocketStatus = 'idle' | 'connecting' | 'connected' | 'disconnected' | 'error'
export type ExportType = 'svg' | 'png' | 'pdf' | 'markdown'
export type RenderStatus = 'pending' | 'success' | 'error'
export interface MermaidRenderEvent {
  requestKey: number
  code: string
  sequence: number
  status: RenderStatus
  message?: string
}
export interface GenerationMetadata {
  generationMode?: string | null
  qualityStatus?: string | null
  reason?: string | null
}

export interface ApiResponse<T> {
  code: number
  message: string
  data: T
  success?: boolean
  trace_id?: string
}

export interface UserProfile {
  id: string
  username: string
  email: string
  role: UserRole
}

export interface AuthSession {
  token: string
  user: UserProfile
}

export interface LoginPayload {
  email: string
  password: string
}

export interface RegisterPayload {
  username: string
  email: string
  password: string
}

export interface Pagination {
  page: number
  pageSize: number
  total: number
}

export interface PaginatedResult<T> {
  list: T[]
  pagination: Pagination
}

export interface ProjectItem {
  id: string
  name: string
  fileCount: number
  indexVersion?: string | null
  sourceType: ProjectSourceType
  repoUrl?: string
  status: ProjectStatus
  diagramCount: number
  updatedAt: string
  createdAt: string
}

export interface ProjectQuery {
  page: number
  pageSize: number
  keyword?: string
}

export interface CreateProjectPayload {
  name: string
  sourceType: ProjectSourceType
  repoUrl?: string
  zipFileName?: string
  zipFile?: File | null
}

export interface FileTreeNode {
  id: string
  name: string
  path: string
  type: 'directory' | 'file'
  children?: FileTreeNode[]
}

export interface CallSite {
  start_line: number
  end_line: number
  start_col: number
  end_col: number
  source: string
  evidence: string
  caller: string
  status: string
  version: string
}

export interface DiagramNodeSource {
  sourceLocations?: DiagramNodeSource[]
  locationLabel?: string
  referenceLine?: number
  referenceKind?: 'retained_default' | 'branch_guard' | 'reviewed'
  alsoCited?: boolean
  evidenceRole?: 'condition' | 'secondary_check' | 'notice' | 'declaration' | 'precondition'
  guardLine?: number
  evidenceNodes?: string[]
  callSites?: Record<string, CallSite[]>
  objectLabel?: string | null
  structureFrom?: string[]
  callsFrom?: string[]
  lineRanges?: [number, number][]
  nodeId?: string | null
  codeVersion?: string | null
  objectType?: string | null
  fileId?: string | null
  symbolId?: string | null
  fileHash?: string | null
  filePath: string | null
  startLine: number | null
  endLine: number | null
  code: string
  unresolved?: boolean
  reason?: string
}

export interface DiagramVersionSummary {
  id: string
  title: string
  type: DiagramType
  version: number
  savedAt: string
}

export interface DiagramDetail {
  versions?: DiagramVersionSummary[]
  codeVersion?: string | null
  analysisTaskId?: number
  id: string
  projectId: string
  title: string
  type: DiagramType
  mermaidCode: string
  version: number
  outdated: boolean
  updatedAt: string
  sourceMap: Record<string, DiagramNodeSource>
  shareUrl?: string
  generationMetadata?: GenerationMetadata
}

export interface FunctionItem {
  version?: string
  accessor?: string
  hash?: string
  id: string
  name: string       // 函数名
  filePath: string   // 所在文件
  startLine: number  // 起始行号
}

export interface IndexedFunction {
  accessor?: string
  hash?: string
  id: number
  name: string
  filePath: string
  startLine: number
  endLine: number
  sourceRevision: string
}

export interface GenerateDiagramPayload {
  instruction: string
  type: DiagramType
  selectedPaths: string[]
  selectedFunction?: string
  functionId?: number
  sourceRevision?: string
}

export interface TaskResult {
  diagram_version?: number
  analysis_scope?: {
    kind: 'project' | 'files' | 'function'
    paths: string[]
    function?: { id?: number; path: string; name: string; qualified_name: string; start_line?: number; end_line?: number }
  }
  code_version?: string | null
  diagram_id?: number | null
  diagnostics?: Array<{ relative_path: string; status: string; message: string }>
  retained_old_index?: boolean
  source_files?: number
  python_files?: number
  symbols?: number
  chunks?: number
  dependencies?: number
}

export type TaskQueryStatus = 'recovering' | 'interrupted'

export interface TaskProgressEvent {
  queryStatus?: TaskQueryStatus
  diagnostics?: Array<{ relative_path: string; status: string; message: string }>
  projectId: string
  taskId: string
  type: 'parse' | 'sync' | 'diagram'
  progress: number
  status: TaskStatus
  message: string
  updatedAt: string
}

export interface TaskItem {
  id: number
  projectId: number
  taskType: string
  status: string
  stage: string
  progress: number
  message: string | null
  resultJson: TaskResult | null
  diagramId: number | null
  timeoutPending?: boolean
  canRetry: boolean
  retryReason: string | null
  retryOf: number | null
  createdAt: string
  finishedAt: string | null
}

export interface ExportResult {
  fileName: string
  mimeType: string
  content: string
}

export interface AdminOverview {
  usageCollectedCalls?: number
  usageUnknownCalls?: number
  userCount: number
  projectCount: number
  taskCount: number
  successRate: number
  activeUsers: number
  tokenUsage: number | null
}

export interface AdminUserItem extends UserProfile {
  lastActiveAt: string
  projectCount: number | null
}
