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

export interface DiagramNodeSource {
  nodeId?: string | null
  codeVersion?: string | null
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

export interface DiagramDetail {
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

export interface GenerateDiagramPayload {
  instruction: string
  type: DiagramType
  selectedPaths: string[]
}

export interface TaskProgressEvent {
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
  resultJson: Record<string, unknown> | null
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

// add ：可分析的函数（函数选择下拉用）
export interface FunctionItem {
  id: string
  name: string       // 函数名
  filePath: string   // 所在文件
  startLine: number  // 起始行号
}

// add：问答返回的代码证据
export interface QaEvidence {
  filePath: string   // 证据所在文件
  startLine: number  // 起始行
  endLine: number    // 结束行
  code: string       // 证据代码片段
}

// add：单轮问答结果
export interface QaAnswer {
  question: string
  answer: string
  evidences: QaEvidence[]
}


// add：历史图列表项（轻量，列表页只展示这些字段）
export interface DiagramHistoryItem {
  id: string
  title: string
  type: DiagramType
  version: number
  updatedAt: string
  outdated: boolean
}
