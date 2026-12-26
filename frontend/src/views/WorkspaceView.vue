<script setup lang="ts">
import { projectNotice } from '@/utils/workspaceNotice'
import { exportCalls } from '@/utils/exportCalls'
// ==============================================
// 1. 引入依赖：Vue核心功能、路由、组件、状态管理、工具函数
// ==============================================
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import { onBeforeRouteLeave, onBeforeRouteUpdate, useRoute, useRouter, type LocationQueryRaw } from 'vue-router'
import { removeDiagramApi, submitDiagramAnalysisApi } from '@/api/diagram'
import { TASK_QUERY_RETRY_DELAYS, trackTask } from '@/api/task'

// 引入页面里的子组件
import MermaidCanvas from '@/components/MermaidCanvas.vue'
import FileTree from '@/components/FileTree.vue'
import SourcePanel from '@/components/SourcePanel.vue'
import ChatPanel from '@/components/ChatPanel.vue'
import QuestionPanel from '@/components/QuestionPanel.vue'
import { fetchFunctionsApi, scenarioFunction } from '@/api/workbench'
import { functionQuery, locateFunction, supportsTestScenarios } from '@/utils/functionIdentity'
import { historySession } from '@/utils/storage'
import { requestData } from '@/api/http'
import type { Evidence } from '@/api/qa'
import type { DiagramNodeSource, DiagramVersionSummary, IndexedFunction, TaskQueryStatus } from '@/types'
import type { DiagramClickPayload } from '@/utils/diagramClick'
import ProgressBar from '@/components/ProgressBar.vue'
import ExportDialog from '@/components/ExportDialog.vue'

// 引入Pinia状态管理（全局数据中心）
import { useDiagramStore } from '@/stores/diagramStore'
import { useProjectStore } from '@/stores/projectStore'
import { useTaskStore } from '@/stores/taskStore'
import { useUserStore } from '@/stores/userStore'

// 引入工具函数（通用功能）
import { collectLeafPaths } from '@/utils/fileTree'
import { downloadSvgAsPdf, downloadSvgAsPng, downloadText } from '@/utils/download'
import { formatDateTime, getProjectStatusLabel } from '@/utils/format'

// 引入TypeScript类型定义（规范变量格式）
import type { ExportType, GenerateDiagramPayload, MermaidRenderEvent } from '@/types'
import type { FlowHighlightResult, FlowStep, HighlightStepTarget } from '@/utils/flowHighlight'

// ==============================================
// 2. 初始化路由 & 状态管理工具
// ==============================================
const route = useRoute()
const router = useRouter()
const userStore = useUserStore()
const projectStore = useProjectStore()
const diagramStore = useDiagramStore()
const taskStore = useTaskStore()

// ==============================================
// 3. 模板引用 & 页面状态变量
// ==============================================
const canvasRef = ref<InstanceType<typeof MermaidCanvas> | null>(null)
const exportVisible = ref(false)
const selectedPaths = ref<string[]>([])
const infoMessage = ref('')
const functionTaskNotice = ref('')
const routeNotice = ref('')
const defaultDiagramKey = ref<string | null>(null)
const visibleNotice = computed(() => routeNotice.value || functionTaskNotice.value || infoMessage.value)
const renderFailed = ref(false)
const renderProblem = ref('')
const renderRequestKey = ref(0)
const generationOperation = ref(0)
const renderCertificate = ref<MermaidRenderEvent | null>(null)
const syncPending = ref(false)
const pendingSubmission = ref<number | null>(null)
const submissionPending = computed(() => pendingSubmission.value !== null)
let pendingFunctionSubmission = false
let progressSequence = 0
let latestProgressOperation = 0
let lastSuccessfulSync = 0
let refreshSequence = 0
const refreshState = ref<'ready' | 'loading' | 'failed'>('ready')
let visibleFunctionTaskId: number | null = null
const functions = ref<IndexedFunction[]>([])
const selectedFunctionId = ref<number | null>(null)
const selectedFunction = computed(() => functions.value.find((item) => item.id === selectedFunctionId.value))
const scenarioSupported = computed(() => supportsTestScenarios(selectedFunction.value?.filePath))
const functionSelectionSequence = ref(0)
const functionListError = ref('')
let functionListRequest = 0
let sourceSelection = 0
const questionSource = ref<{ label: string; source: DiagramNodeSource } | null>(null)
const submittedAnalyses = ref<Array<{
  id: number; message: string; diagramId: number | null; diagramVersion?: number; queryStatus?: TaskQueryStatus
}>>([])
const analysisTrackers = reactive(new Map<number, ReturnType<typeof trackTask>>())
const aiTool = ref<'diagram' | 'qa'>('diagram')
const renderedFlowSteps = ref<FlowStep[]>([])
const selectedStepIds = ref<string[]>([])
const highlightSummary = ref('')

const availableFlowSteps = computed(() => renderedFlowSteps.value.map((step) => {
  const source = Object.prototype.hasOwnProperty.call(diagramStore.visibleSourceMap, step.id)
    ? diagramStore.visibleSourceMap[step.id] : undefined
  return {
    ...step,
    certain: Boolean(source && !source.unresolved && source.filePath
      && source.evidenceRole !== 'notice' && source.evidenceRole !== 'declaration'),
    structureFrom: source?.structureFrom,
    callsFrom: source?.callsFrom,
    location: source?.filePath ? source.filePath + ':' + (source.referenceLine ?? source.startLine) : '',
  }
}))
const highlightedSteps = computed<HighlightStepTarget[]>(() =>
  availableFlowSteps.value.filter((item) => selectedStepIds.value.includes(item.id)),
)

function handleFlowSteps(steps: FlowStep[], code: string, requestKey: number): void {
  if (requestKey === renderRequestKey.value && code === diagramStore.editorContent) {
    renderedFlowSteps.value = steps
    selectedStepIds.value = selectedStepIds.value.filter((id) => steps.some((step) => step.id === id))
  }
}

function toggleFlowStep(step: FlowStep): void {
  selectedStepIds.value = selectedStepIds.value.includes(step.id)
    ? selectedStepIds.value.filter((id) => id !== step.id)
    : [...selectedStepIds.value, step.id]
}

function clearFlowHighlights(): void {
  selectedStepIds.value = []
  highlightSummary.value = ''
  canvasRef.value?.clearHighlights?.()
}

function handleHighlightApplied(result: FlowHighlightResult): void {
  const parts: string[] = []
  if (result.matchedIds.length) parts.push('已高亮 ' + result.matchedIds.length + ' 个确定步骤')
  if (result.ignoredUncertain.length) parts.push('未确认：' + result.ignoredUncertain.join('、'))
  if (result.unmatched.length) parts.push('当前图中未找到：' + result.unmatched.join('、'))
  highlightSummary.value = parts.join('；')
}

watch(() => diagramStore.selectedHistoryKey, clearFlowHighlights)

// ==============================================
// 4. 面板尺寸变量（拖拽时动态修改）
// ==============================================
const leftPanelWidth = ref(250)
const bottomPanelHeight = ref(180)
const sourcePanelWidth = ref(200)
const aiPanelWidth = ref(200)
const chatPanelHeight = ref(350)      
const progressPanelHeight = ref(300 )  

// ==============================================                         
// 5. 面板显示/隐藏控制变量  
// ==============================================
const leftPanelVisible = ref(true)
const bottomPanelVisible = ref(true)
const sourcePanelVisible = ref(true)
const aiPanelVisible = ref(true)
const noticeVisible = ref(true)

// ==============================================
// 6. 拖拽状态变量
// ==============================================
const isDragging = ref(false)
const dragType = ref<'left' | 'bottom' | 'right' | 'source' | 'ai' | 'chat' | 'progress' |  null>(null)

// ==============================================
// 7. 计算属性：从路由自动获取项目ID
// ==============================================
const projectId = computed(() => String(route.params.projectId))
const requestedDiagramId = computed(() => {
  const id = Number(route.query?.diagramId)
  return Number.isSafeInteger(id) && id > 0 ? id : null
})
const requestedDiagramVersion = computed(() => {
  const version = Number(route.query?.version)
  return Number.isSafeInteger(version) && version > 0 ? version : undefined
})

async function setDiagramRoute(diagramId: number | null, version?: number, addHistoryEntry = false): Promise<void> {
  if (requestedDiagramId.value === diagramId && requestedDiagramVersion.value === version) return
  const query: LocationQueryRaw = { ...route.query }
  if (diagramId !== null) query.diagramId = String(diagramId)
  else delete query.diagramId
  if (version) query.version = String(version)
  else delete query.version
  if (addHistoryEntry) await router.push({ query })
  else await router.replace({ query })
}

const currentProject = computed(() => projectStore.currentProject)
watch([
  projectId, () => diagramStore.selectedHistoryKey, () => currentProject.value?.indexVersion,
  () => currentProject.value?.status === 'outdated', () => diagramStore.currentDiagram?.outdated,
], () => { noticeVisible.value = true })
let projectLoadSequence = 0

function selectFunction(id: number | null): void {
  if (id === selectedFunctionId.value) return
  selectedFunctionId.value = id
  functionSelectionSequence.value += 1
  clearQuestionSource()
  functionTaskNotice.value = ''
  if (visibleFunctionTaskId !== null && taskStore.currentTask?.taskId === String(visibleFunctionTaskId)) {
    taskStore.currentTask = null
  }
  visibleFunctionTaskId = null
  if (pendingFunctionSubmission) {
    pendingFunctionSubmission = false
    pendingSubmission.value = null
  }
}

function workspaceSelection() {
  const origin = route.fullPath
  const diagram = diagramStore.currentDiagram
  const scope = selectedFunction.value ? scenarioFunction(selectedFunction.value) : null
  const selected = questionSource.value
  const evidence = selected && { label: selected.label, file: selected.source.filePath,
    start: selected.source.startLine, end: selected.source.endLine, revision: selected.source.codeVersion }
  const state = window.history.state
  const session = historySession()
  const pending = requestedDiagramId.value !== null && !routeMatchesDiagram.value
  const old = state?.workspaceSelection
  const sameEntry = pending && old?.origin === origin && old.position === state.position &&
    old.session === session && old.owner === userStore.user?.id && old.project === projectId.value &&
    String(old.diagram) === String(requestedDiagramId.value) && old.version === requestedDiagramVersion.value
  return { origin, position: state?.position, session,
    project: projectId.value, owner: userStore.user?.id, scope,
    diagram: pending ? String(requestedDiagramId.value) : diagram?.id,
    version: pending ? requestedDiagramVersion.value : diagram?.version, tool: aiTool.value,
    evidence, object: pending ? (sameEntry ? old.object : null) : diagramStore.selectedObject }
}

function rememberWorkspaceSelection(selection?: ReturnType<typeof workspaceSelection>) {
  const state = window.history.state
  if (!state || state.current !== route.fullPath || !Number.isInteger(state.position) ||
      currentProject.value?.id !== projectId.value) return
  if (!selection && !belongsToWorkspace(state.workspaceSelection, state.position)) return
  const context = selection ?? workspaceSelection()
  if (context.session) window.history.replaceState({ ...state, workspaceSelection: JSON.parse(JSON.stringify(context)) }, '')
}

function chooseTool(tool: typeof aiTool.value) {
  sourceSelection++
  aiTool.value = tool
  rememberWorkspaceSelection()
}

function chooseFunction(id: number | null) {
  selectFunction(id)
  rememberWorkspaceSelection()
}

async function openScenarios() {
  const fn = selectedFunction.value
  if (!scenarioSupported.value || !fn?.hash || currentProject.value?.id !== projectId.value || currentProject.value.status !== 'ready') return
  const scope = scenarioFunction(fn)
  const diagram = diagramStore.currentDiagram
  const origin = router.resolve({ path: route.path, query: { ...route.query,
    ...(diagram ? { diagramId: diagram.id, version: String(diagram.version) } : {}) } }).fullPath
  if (origin !== route.fullPath) {
    await router.replace(origin)
    if (route.fullPath !== origin || selectedFunction.value !== fn) return
  }
  const previous = workspaceSelection()
  // Update this entry before leaving, including source selections made after the function changed.
  rememberWorkspaceSelection(previous)
  await router.push({ path: route.path + '/scenarios',
    query: { ...functionQuery(scope, projectId.value), returnTo: origin },
    state: { scenarioOrigin: JSON.parse(JSON.stringify(previous)) } })
}

function belongsToWorkspace(ctx: ReturnType<typeof workspaceSelection> | undefined, position: number) {
  return ctx && ctx.session && ctx.session === historySession() && ctx.owner === userStore.user?.id &&
    ctx.project === projectId.value && ctx.origin === route.fullPath && ctx.position === position
}

function returnContext() {
  const state = { ...window.history.state }
  const fallback = state.scenarioReturn
  if (!state.workspaceSelection && !fallback) return
  const current = state.current === route.fullPath
    ? [state.workspaceSelection, fallback].find(ctx => belongsToWorkspace(ctx, state.position)) : undefined
  if (fallback) {
    delete state.scenarioReturn
    // Older scenario entries only have the departure snapshot. Bind it to the workspace on first return.
    if (current) state.workspaceSelection = current
    window.history.replaceState(state, '')
  }
  return current
}

function resetFunctions(): void {
  functionListRequest += 1
  selectFunction(null)
  functions.value = []
  functionListError.value = ''
}

async function loadFunctions(target: string): Promise<void> {
  const request = ++functionListRequest
  const projectVisit = projectLoadSequence
  const isCurrent = () => request === functionListRequest && projectVisit === projectLoadSequence && projectId.value === target
  functionListError.value = ''
  try {
    const items = await fetchFunctionsApi(target)
    if (!isCurrent()) return
    const previous = selectedFunction.value
    functions.value = items
    if (previous && !items.some((item) => item.id === previous.id && item.sourceRevision === previous.sourceRevision)) {
      selectFunction(null)
    }
  } catch (cause) {
    if (!isCurrent()) return
    selectFunction(null)
    functions.value = []
    functionListError.value = cause instanceof Error ? cause.message : '函数列表加载失败'
  }
}

function clearQuestionSource(): void {
  questionSource.value = null
}

function locateQuestionSource(evidence: Evidence, revision: string | null): void {
  sourceSelection++
  questionSource.value = {
    label: evidence.symbol ? '问答依据 · ' + evidence.symbol : '问答依据',
    source: {
      filePath: evidence.file, startLine: evidence.start_line, endLine: evidence.end_line,
      code: evidence.content, codeVersion: evidence.revision || revision,
    },
  }
  sourcePanelVisible.value = true
  rememberWorkspaceSelection()
}

function locateDiagramSource(payload: DiagramClickPayload): void {
  sourceSelection++
  clearQuestionSource()
  diagramStore.selectObject(payload)
  sourcePanelVisible.value = true
  rememberWorkspaceSelection()
}

watch(() => diagramStore.selectedHistoryKey, clearQuestionSource)
watch([aiTool, aiPanelVisible, projectId], clearQuestionSource, { flush: 'sync' })

watch(
  () => diagramStore.editorContent,
  (code) => {
    renderProblem.value = ''
    if (renderCertificate.value && renderCertificate.value.code !== code) {
      renderCertificate.value = null
      renderFailed.value = true
    }
  },
)

function invalidateGenerationState(): void {
  generationOperation.value += 1
  renderRequestKey.value += 1
  renderedFlowSteps.value = []
  renderCertificate.value = null
  renderFailed.value = true
}

function handleRenderPending(event: MermaidRenderEvent): void {
  if (event.requestKey !== renderRequestKey.value || event.code !== diagramStore.editorContent) return
  renderedFlowSteps.value = []
  renderProblem.value = ''
  renderCertificate.value = null
  renderFailed.value = true
}

// 只展示服务端定义的分析范围提示，不把模型文本直接拼进 Markdown。
const scopeWarning = computed(() => {
  const meta = diagramStore.generationMetadata
  if (meta?.generationMode !== 'business' && meta?.generationMode !== 'edited') return ''
  const warnings: string[] = []
  if (meta.reason?.includes('省略部分源码')) warnings.push('模型上下文已省略部分源码。')
  if (meta.reason?.includes('目标代码证据不足')) warnings.push('目标代码证据不足，请结合完整源码核对。')
  return warnings.join('')
})

function handleRenderSuccess(event: MermaidRenderEvent): void {
  if (event.requestKey !== renderRequestKey.value || event.code !== diagramStore.editorContent) return
  renderCertificate.value = event
  renderFailed.value = false
  const metadata = diagramStore.generationMetadata
  const renderedNotice = metadata?.generationMode === 'edited'
    ? '编辑后的图表；原始生成来源仅供参考。'
    : metadata?.generationMode === 'structural_fallback'
    ? `结构降级视图：${metadata.reason || '模型结果不可用'}`
    : metadata?.qualityStatus === 'unverified'
      ? '模型生成图已渲染，业务关系尚未验证。'
      : '图表已渲染'
  const notice = metadata?.generationMode === 'business' && metadata.reason?.includes('容量省略调用')
    ? [renderedNotice, metadata.reason].join(' ')
    : renderedNotice
  infoMessage.value = infoMessage.value === projectNotice('') ? projectNotice(notice) : notice
}

function handleRenderError(event: MermaidRenderEvent): void {
  if (event.requestKey !== renderRequestKey.value) return
  renderCertificate.value = null
  renderFailed.value = true
  renderProblem.value = event.message || 'Mermaid 渲染失败'
  infoMessage.value = renderProblem.value
}

watch(
  () => [renderCertificate.value, diagramStore.selectedHistoryKey] as const,
  ([certificate]) => {
    if (certificate?.status === 'success' && certificate.requestKey === renderRequestKey.value) {
      void diagramStore.validateDraftMapping(certificate.code)
    }
  },
)

// ==============================================
// 8. 页面初始化函数
// ==============================================
function trimAnalyses(): void {
  // 等待查询结果的旧任务仍可能需要手动重查。
  submittedAnalyses.value = submittedAnalyses.value.filter((run, index) => index < 4 || analysisTrackers.has(run.id))
}

const visibleAnalyses = computed(() => submittedAnalyses.value.filter((run, index) => index < 4 || run.queryStatus))

function stopTrackingAnalyses(): void {
  routeNotice.value = ''
  defaultDiagramKey.value = null
  for (const tracker of analysisTrackers.values()) tracker.stop()
  analysisTrackers.clear()
  submittedAnalyses.value = []
  visibleFunctionTaskId = null
  functionTaskNotice.value = ''
  pendingFunctionSubmission = false
  pendingSubmission.value = null
}

async function loadWorkspaceDiagram(targetProjectId: string): Promise<void> {
  const diagramId = requestedDiagramId.value
  const version = requestedDiagramVersion.value
  const visit = projectLoadSequence
  const operation = generationOperation.value
  const canApply = () => visit === projectLoadSequence && targetProjectId === projectId.value
    && operation === generationOperation.value
    && requestedDiagramId.value === diagramId && requestedDiagramVersion.value === version
  await openRouteDiagram(targetProjectId, diagramId, version, canApply)
}

async function openRouteDiagram(
  targetProjectId: string, diagramId: number | null, version: number | undefined, canApply: () => boolean,
): Promise<boolean> {
  const opened = await diagramStore.openDiagram(targetProjectId, diagramId, canApply, version, { manual: true })
  if (!opened || !canApply()) return false
  if (diagramId === null) {
    defaultDiagramKey.value = diagramStore.selectedHistoryKey
    if (!diagramStore.currentDiagram) routeNotice.value = '当前项目暂无图表'
  }
  renderRequestKey.value += 1
  return true
}

async function bootstrap() {
  stopTrackingAnalyses()
  const sequence = ++projectLoadSequence
  const targetProjectId = projectId.value
  invalidateGenerationState()
  diagramStore.resetForProject(targetProjectId)
  resetFunctions()
  const initialSelection = generationOperation.value
  const initialFunction = functionSelectionSequence.value
  const initialSource = sourceSelection
  const context = returnContext()
  void diagramStore.loadHistoryCatalog(targetProjectId)
  taskStore.disconnect()
  taskStore.currentTask = null
  taskStore.taskHistory = []
  try {
    infoMessage.value = '正在加载项目…'
    await projectStore.fetchProjects()
    if (sequence !== projectLoadSequence || projectId.value !== targetProjectId) return
    await projectStore.selectProject(targetProjectId)
    if (sequence !== projectLoadSequence) return
    // 文件树就绪后已可生成，进度跟踪不应依赖首次读图是否成功。
    taskStore.connect(targetProjectId)
    selectedPaths.value = collectLeafPaths(projectStore.fileTree)
    const loadedFunctions = loadFunctions(targetProjectId)
    if (initialSelection === generationOperation.value) await loadWorkspaceDiagram(targetProjectId)
    if (sequence !== projectLoadSequence) return
    if (context) {
      await loadedFunctions
      if (sequence !== projectLoadSequence || projectId.value !== targetProjectId) return
      const unchanged = () => sequence === projectLoadSequence && projectId.value === context.project
        && initialSelection === generationOperation.value && context.origin === route.fullPath
        && context.session === historySession() && userStore.user?.id === context.owner
        && diagramStore.currentDiagram?.id === context.diagram && diagramStore.currentDiagram?.version === context.version
      if (unchanged()) {
        const scope = context.scope
        const match = scope && locateFunction(functions.value.map(scenarioFunction), scope)
        const restoreFunction = initialFunction === functionSelectionSequence.value &&
          (aiTool.value !== 'qa' || initialSource === sourceSelection)
        if (restoreFunction && scope) {
          if (match && match.hash === scope.hash) selectFunction(Number(match.id))
          else functionListError.value = '原函数已变更或无法唯一定位，请重新选择。'
        }
        if (initialSource === sourceSelection) {
          aiTool.value = context.tool
          if (context.object) diagramStore.selectObject(context.object)
        }
        const locator = context.evidence
        if (restoreFunction && initialSource === sourceSelection && locator?.revision && match &&
            match.version === locator.revision && match.hash === scope.hash) {
          const selection = functionSelectionSequence.value
          try {
            const result = await requestData<{ project_id: number; index_version: string; file_path: string;
              start_line: number; end_line: number; code: string }>({ url: '/api/projects/' + targetProjectId + '/source',
              method: 'get', params: { index_version: locator.revision, file_path: locator.file,
                start_line: locator.start, end_line: locator.end } })
            if (unchanged() && selection === functionSelectionSequence.value && initialSource === sourceSelection
                && aiTool.value === context.tool && String(result.project_id) === targetProjectId
                && result.index_version === locator.revision && result.file_path === locator.file
                && result.start_line === locator.start && result.end_line === locator.end) {
              questionSource.value = { label: locator.label, source: { filePath: result.file_path, startLine: result.start_line,
                endLine: result.end_line, code: result.code, codeVersion: result.index_version } }
            }
          } catch {
            if (unchanged() && selection === functionSelectionSequence.value && initialSource === sourceSelection)
              routeNotice.value = '问答源码定位无法核验，请重新选择依据。'
          }
        }
      }
    }
    if (sequence !== projectLoadSequence || projectId.value !== targetProjectId) return
    if (initialSelection === generationOperation.value && !renderProblem.value) {
      infoMessage.value = projectNotice(renderCertificate.value ? infoMessage.value : '')
    }
  } catch (cause) {
    if (sequence === projectLoadSequence) {
      infoMessage.value = cause instanceof Error ? cause.message : '项目加载失败'
    }
  }
}

// ==============================================
// 8.1 项目切换处理
// ==============================================
async function handleProjectChange(newProjectId: string) {
  removing.value = false
  syncPending.value = false
  refreshState.value = 'ready'
  stopTrackingAnalyses()
  const sequence = ++projectLoadSequence
  invalidateGenerationState()
  infoMessage.value = ''
  taskStore.disconnect()
  taskStore.currentTask = null
  taskStore.taskHistory = []
  diagramStore.resetForProject(newProjectId)
  resetFunctions()
  const initialSelection = generationOperation.value
  void diagramStore.loadHistoryCatalog(newProjectId)
  selectedPaths.value = []
  try {
    await projectStore.selectProject(newProjectId)
    if (sequence !== projectLoadSequence) return
    taskStore.connect(newProjectId)
    selectedPaths.value = collectLeafPaths(projectStore.fileTree)
    void loadFunctions(newProjectId)
    if (initialSelection === generationOperation.value) await loadWorkspaceDiagram(newProjectId)
  } catch (cause) {
    if (sequence === projectLoadSequence) {
      infoMessage.value = cause instanceof Error ? cause.message : '项目切换失败'
    }
  }
}

// ==============================================
// 9. 生成图表
// ==============================================
async function handleGenerate(
  { useCurrentFunction, ...payload }: Omit<GenerateDiagramPayload, 'selectedPaths'> & { useCurrentFunction?: boolean },
): Promise<void> {
  if (submissionPending.value || refreshState.value !== 'ready') return
  const scope = useCurrentFunction ? selectedFunction.value : undefined
  if (useCurrentFunction && (!scope || currentProject.value?.status !== 'ready'
    || (currentProject.value.indexVersion && currentProject.value.indexVersion !== scope.sourceRevision))) {
    infoMessage.value = '请从当前索引重新选择函数'
    return
  }
  if (!scope && selectedPaths.value.length === 0) {
    infoMessage.value = '请至少选择一个已解析文件'
    return
  }
  const targetProjectId = projectId.value
  const viewSequence = projectLoadSequence
  const operation = ++generationOperation.value
  const progress = ++progressSequence
  const submittedRevision = currentProject.value?.indexVersion
  const selectionAtSubmit = functionSelectionSequence.value
  const isActiveProject = () => viewSequence === projectLoadSequence && targetProjectId === projectId.value
  const isCurrentScope = () => !scope || (selectionAtSubmit === functionSelectionSequence.value
    && selectedFunction.value?.id === scope.id && selectedFunction.value.sourceRevision === scope.sourceRevision
    && (!currentProject.value?.indexVersion || currentProject.value.indexVersion === scope.sourceRevision))
  const canOpen = () => isActiveProject() && operation === generationOperation.value && isCurrentScope()
    && progress > lastSuccessfulSync
    && (!currentProject.value?.indexVersion || !submittedRevision || currentProject.value.indexVersion === submittedRevision)
    && (!scope || currentProject.value?.status === 'ready')
  const showSubmission = () => isActiveProject() && progress >= latestProgressOperation && pendingSubmission.value === operation && isCurrentScope()
  const showTask = () => isActiveProject() && progress === latestProgressOperation && isCurrentScope()
  const submissionNotice = scope ? functionTaskNotice : infoMessage
  pendingSubmission.value = operation
  pendingFunctionSubmission = Boolean(scope)
  functionTaskNotice.value = ''
  submissionNotice.value = '正在提交图表任务…'
  try {
    const request: GenerateDiagramPayload = scope
      ? { ...payload, selectedPaths: [scope.filePath], functionId: scope.id, sourceRevision: scope.sourceRevision }
      : { ...payload, selectedPaths: [...selectedPaths.value] }
    const taskId = await submitDiagramAnalysisApi(targetProjectId, request)
    if (!isActiveProject()) return
    const run = reactive({
      id: taskId, message: '已提交，等待执行',
      diagramId: null as number | null, diagramVersion: undefined as number | undefined,
      queryStatus: undefined as TaskQueryStatus | undefined,
    })
    submittedAnalyses.value.unshift(run)
    trimAnalyses()
    // 提交在途或失败时，仍由当前任务更新进度，直到新任务有可显示的编号。
    const showPending = showSubmission()
    if (showPending) {
      latestProgressOperation = progress
      submissionNotice.value = ''
      visibleFunctionTaskId = scope ? taskId : null
    }
    taskStore.record(targetProjectId, taskId, 'diagram', 'pending', 0, run.message, undefined, showPending)
    const updateQueryStatus = (status: TaskQueryStatus) => {
      run.queryStatus = status
      taskStore.setQueryStatus(targetProjectId, taskId, status, showTask())
    }
    const tracker = trackTask(taskId, async (task) => {
      if (!isActiveProject()) return
      if (String(task.projectId) !== targetProjectId || task.taskType !== 'diagram') {
        throw new Error('任务与提交的项目不一致')
      }
      run.queryStatus = undefined
      run.message = task.message || (task.status === 'success' ? '图表生成完成'
        : task.stage === 'timeout' ? '图表任务执行超时'
        : task.status === 'failed' ? '图表生成失败' : '等待后台执行')
      taskStore.record(
        targetProjectId, taskId, 'diagram', task.status, task.progress, run.message, task.resultJson?.diagnostics, showTask(),
      )
      if (task.status === 'pending' || task.status === 'running') return
      analysisTrackers.delete(taskId)
      trimAnalyses()
      if (task.status === 'success') {
        run.diagramId = task.diagramId
        run.diagramVersion = task.resultJson?.diagram_version
        if (run.diagramId === null) {
          run.message = '任务已完成，结果未记录图表编号'
        } else if (scope && (task.resultJson?.code_version !== scope.sourceRevision
          || task.resultJson.analysis_scope?.function?.id !== scope.id
          || task.resultJson.analysis_scope.function.path !== scope.filePath || !run.diagramVersion)) {
          run.message = '任务结果与所选函数或源码版本不一致，请在任务中心核对'
          run.diagramId = null
        } else if (canOpen()) {
          try {
            const opened = await diagramStore.openDiagram(targetProjectId, run.diagramId, canOpen, run.diagramVersion)
            if (!opened) void diagramStore.loadHistoryCatalog(targetProjectId)
            if (opened && canOpen()) {
              routeNotice.value = ''
              renderRequestKey.value += 1
              await setDiagramRoute(run.diagramId, run.diagramVersion)
            }
          } catch (error) {
            if (canOpen()) run.message = error instanceof Error ? error.message : '任务已完成，图表读取失败'
          }
        } else {
          void diagramStore.loadHistoryCatalog(targetProjectId)
        }
      }
    }, (_error, recovering) => {
      if (isActiveProject()) updateQueryStatus(recovering ? 'recovering' : 'interrupted')
    }, TASK_QUERY_RETRY_DELAYS)
    analysisTrackers.set(taskId, {
      stop: tracker.stop,
      retry() {
        if (!isActiveProject() || run.queryStatus !== 'interrupted') return
        updateQueryStatus('recovering')
        tracker.retry()
      },
    })
  } catch (cause) {
    if (!isActiveProject()) return
    const failedTaskId = (cause as { taskId?: number } | null)?.taskId
    if (failedTaskId) {
      await taskStore.loadTask(targetProjectId, failedTaskId, 'diagram', showSubmission)
      if (showSubmission() && taskStore.currentTask?.taskId === String(failedTaskId)) {
        latestProgressOperation = progress
        visibleFunctionTaskId = scope ? failedTaskId : null
      }
    }
    if (showSubmission()) submissionNotice.value = cause instanceof Error ? cause.message : '图表任务提交失败'
  } finally {
    if (isActiveProject() && pendingSubmission.value === operation) {
      pendingSubmission.value = null
      pendingFunctionSubmission = false
    }
  }
}

// ==============================================
// 10. 保存Mermaid源码到后端
// ==============================================
const awaitingDraftCheck = computed(() => diagramStore.dirty && diagramStore.baseLocations > 0
  && (diagramStore.draftCheck === 'pending' || diagramStore.draftCheck === 'idle'))

async function handleSave() {
  const certificate = renderCertificate.value
  const currentCode = diagramStore.editorContent
  if (editorReadonly.value || diagramStore.isViewingHistory || diagramStore.saving) return
  if (!diagramStore.currentDiagram || !currentCode.trim() || renderFailed.value || diagramStore.loading
    || !certificate || certificate.status !== 'success' || certificate.code !== currentCode
    || certificate.requestKey !== renderRequestKey.value) {
    infoMessage.value = '当前图表尚未成功渲染，无法保存。'
    return
  }
  if (diagramStore.dirty && diagramStore.baseLocations) {
    if (awaitingDraftCheck.value) return
    const warning = diagramStore.draftCheck === 'failed'
      ? '草稿源码定位核验失败，无法确认原有的 ' + diagramStore.baseLocations + ' 处定位是否保留。'
      : diagramStore.lostLocations ? '保存后将有 ' + diagramStore.lostLocations + ' 处源码定位无法保留。' : ''
    if (warning && !window.confirm(warning + '是否继续保存？')) return
  }
  routeNotice.value = ''
  infoMessage.value = '正在保存…'
  const targetProjectId = projectId.value
  const visit = projectLoadSequence
  const baseKey = diagramStore.selectedHistoryKey
  const isCurrentProject = () => visit === projectLoadSequence && targetProjectId === projectId.value
  generationOperation.value += 1
  try {
    const saved = await diagramStore.saveDiagram(targetProjectId)
    if (!saved || !isCurrentProject() || diagramStore.selectedHistoryKey !== saved.id + ':v' + saved.version) return
    const target = renameTarget.value
    if (target && target.id + ':v' + target.version === baseKey && target.title === saved.title) {
      // 只有本次实际保存的版本可以继承正在编辑的标题。
      renameTarget.value = { ...target, version: saved.version, savedAt: saved.updatedAt }
    }
    const pinDefault = requestedDiagramId.value === null && defaultDiagramKey.value === baseKey
    await setDiagramRoute(Number(saved.id), saved.version, pinDefault)
    if (!isCurrentProject() || diagramStore.selectedHistoryKey !== saved.id + ':v' + saved.version) return
    routeNotice.value = ''
    infoMessage.value = diagramStore.generationMetadata?.generationMode === 'edited'
      ? '编辑后的图表已保存。' : 'Mermaid 已保存。'
  } catch (cause) {
    if (isCurrentProject() && diagramStore.selectedHistoryKey === baseKey) {
      routeNotice.value = ''
      infoMessage.value = cause instanceof Error ? cause.message : '保存失败'
    }
  }
}

// ==============================================
// 11. 导出功能
// ==============================================
const routeMatchesDiagram = computed(() => {
  const diagram = diagramStore.currentDiagram
  const id = requestedDiagramId.value
  const version = requestedDiagramVersion.value
  return diagram?.projectId === projectId.value && (id === null
    ? defaultDiagramKey.value === diagramStore.selectedHistoryKey
    : diagram.id === String(id) && (version === undefined || diagram.version === version))
})
const exportTarget = computed(() => {
  const diagram = diagramStore.currentDiagram
  if (!diagram || !routeMatchesDiagram.value || diagramStore.pendingHistoryKey) return null
  const draft = diagramStore.dirty
  const code = draft ? diagramStore.editorContent : diagram.mermaidCode
  const sources = draft ? diagramStore.visibleSourceMap : diagram.sourceMap
  const locationDetails = Object.entries(sources)
    .filter(([key, item]) => diagram.codeVersion && !item.unresolved && item.nodeId === key
      && item.filePath && item.codeVersion === diagram.codeVersion)
    .flatMap(([key, item]) => (item.sourceLocations?.length ? item.sourceLocations : [item])
      .filter((loc) => !loc.unresolved && loc.nodeId === key && loc.filePath && loc.codeVersion === diagram.codeVersion)
      .map((loc) => ({
        node_id: key, file_path: loc.filePath, start_line: loc.startLine ?? null, end_line: loc.endLine ?? null,
        reference_line: loc.referenceLine ?? null, location_label: loc.locationLabel ?? null,
        reference_kind: loc.referenceKind ?? (loc.referenceLine == null ? null : 'model'),
        ...(loc.guardLine && { guard_line: loc.guardLine, evidence_nodes: loc.evidenceNodes }),
        ...(loc.alsoCited && { also_cited: true }),
        ...(loc.evidenceRole && { evidence_role: loc.evidenceRole }),
      })))
  const title = diagram.title.replace(/[\\/:*?"<>|]/g, '_') || 'diagram'
  const suffix = draft ? '_from_v' + diagram.version + '_draft' : '_v' + diagram.version
  return {
    key: diagram.projectId + '/' + diagramStore.selectedHistoryKey,
    title: diagram.title,
    code,
    scopeWarning: scopeWarning.value,
    proof: {
      project: diagram.projectId, diagram: diagram.id, version: diagram.version,
      revision: diagram.codeVersion ?? null, draft,
      calls: exportCalls(code, sources, diagram.codeVersion),
      locations: locationDetails.map((loc) => [loc.node_id, loc.file_path, loc.start_line, loc.end_line]),
      location_details: locationDetails,
    },
    draft,
    label: '图 #' + diagram.id + (draft ? ' · 来源 v' : ' · v') + diagram.version,
    baseName: title + '_id' + diagram.id + suffix,
  }
})
const exportDialogKey = ref('')
const dialogExportTarget = computed(() => {
  const target = exportTarget.value
  return exportVisible.value && target?.key === exportDialogKey.value ? target : null
})
const exportBusy = ref(false)
const exportFeedback = ref('')

const imageExportStatus = computed(() => {
  if (!routeMatchesDiagram.value || diagramStore.pendingHistoryKey) return '正在读取所选图表版本…'
  const target = dialogExportTarget.value
  if (exportTarget.value && !target) return '图表已切换，请重新打开导出窗口'
  if (!target?.code.trim()) return '当前没有可导出的图表'
  if (renderProblem.value) return 'Mermaid 渲染失败，图片导出不可用'
  const certificate = renderCertificate.value
  if (diagramStore.loading || renderFailed.value || !certificate
    || certificate.code !== target.code || certificate.requestKey !== renderRequestKey.value) {
    return '正在等待当前图表渲染…'
  }
  return ''
})

function confirmDraftDiscard(): boolean {
  return window.confirm('当前图表有未保存的修改。要放弃草稿并切换版本吗？')
}

function canLeaveWorkspace(): boolean {
  if (diagramStore.saving) {
    routeNotice.value = '请等待当前图表保存完成，再离开工作台'
    return false
  }
  return !diagramStore.dirty || window.confirm('当前图表有未保存的修改。要放弃草稿并离开工作台吗？')
}

onBeforeRouteLeave((to) => {
  const approved = (to?.path === '/login' && !userStore.isAuthenticated) || canLeaveWorkspace()
  // A completed background request must not replace an approved navigation
  // during the interval before Vue unmounts the workspace.
  if (approved) generationOperation.value += 1
  return approved
})
onBeforeRouteUpdate((to, from) => to.params.projectId === from.params.projectId || canLeaveWorkspace())

function protectDocumentUnload(event: BeforeUnloadEvent): void {
  event.preventDefault()
  event.returnValue = true
}

watch(() => diagramStore.dirty || diagramStore.saving, (protect, _previous, onCleanup) => {
  if (!protect) return
  window.addEventListener('beforeunload', protectDocumentUnload)
  onCleanup(() => window.removeEventListener('beforeunload', protectDocumentUnload))
}, { immediate: true, flush: 'sync' })

async function handleTaskDiagramLink(event: MouseEvent, diagramId: number, version?: number): Promise<void> {
  if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return
  event.preventDefault()
  if (diagramStore.saving) {
    infoMessage.value = '请等待当前图表保存完成，再打开任务图表'
    return
  }
  const sameVersion = diagramStore.selectedHistoryKey === diagramId + ':v' + version
  const discardDraft = diagramStore.dirty && !sameVersion
  if (discardDraft && !confirmDraftDiscard()) return

  routeNotice.value = ''
  const targetProjectId = projectId.value
  const operation = ++generationOperation.value
  const isCurrent = () => targetProjectId === projectId.value && operation === generationOperation.value
  try {
    const opened = await diagramStore.openDiagram(targetProjectId, diagramId, isCurrent, version, { manual: true, discardDraft })
    if (!isCurrent()) return
    if (!opened) {
      infoMessage.value = '当前图表有新修改，请保存后再打开任务图表'
      return
    }
    if (!sameVersion) renderRequestKey.value += 1
    await setDiagramRoute(diagramId, diagramStore.currentDiagram?.version, true)
  } catch (error) {
    if (isCurrent()) infoMessage.value = error instanceof Error ? error.message : '无法打开任务图表'
  }
}

const removing = ref(false)
const diagramTypeLabels = {
  flowchart: '流程图', sequenceDiagram: '时序图', stateDiagram: '状态图', classDiagram: '架构类图',
}
const managedDiagrams = computed(() => {
  const latest = new Map<string, DiagramVersionSummary>()
  for (const entry of diagramStore.historyList) {
    const previous = latest.get(entry.id)
    if (!previous || entry.version > previous.version) latest.set(entry.id, entry)
  }
  return [...latest.values()]
})
const managementDisabled = computed(() => removing.value || diagramStore.dirty || diagramStore.saving
  || diagramStore.loading || Boolean(diagramStore.pendingHistoryKey))
const renameTarget = ref<DiagramVersionSummary | null>(null)
const renamingDiagramId = ref<string | null>(null)
// 同一张图改名成功或冲突都会改变版本。等待结果时不能在旧版本上开始新草稿。
const editorReadonly = computed(() => removing.value || diagramStore.currentRemoved || (diagramStore.isViewingHistory && !diagramStore.dirty)
  || Boolean(diagramStore.pendingHistoryKey) || renamingDiagramId.value === diagramStore.currentDiagram?.id)
const renameTitle = ref('')
const staleRename = ref<DiagramVersionSummary | null>(null)
const renameInputs = ref<HTMLInputElement[]>([])
const canRename = computed(() => !renamingDiagramId.value && !managementDisabled.value && !!renameTitle.value.trim()
  && !(staleRename.value && staleRename.value.id === renameTarget.value?.id
    && staleRename.value.version === renameTarget.value.version)
  && renameTitle.value.trim() !== renameTarget.value?.title && renameTitle.value.trim().length <= 128)

watch(projectId, () => {
  renameTarget.value = null
  renamingDiagramId.value = null
  staleRename.value = null
})
watch(managedDiagrams, (entries) => {
  const target = renameTarget.value
  if (!target) return
  const latest = entries.find((entry) => entry.id === target.id)
  // 后台刷新不能替用户同意覆盖别人的改名。冲突提示后才允许按新版本重试。
  if (!latest || (latest.version > target.version && latest.title === renameTitle.value.trim()
    && latest.title !== target.title)) {
    renameTarget.value = null
  } else if (staleRename.value?.id === target.id && staleRename.value.version === target.version
    && latest.version > target.version) {
    renameTarget.value = latest
  }
})

async function startRename(entry: DiagramVersionSummary): Promise<void> {
  renameTarget.value = entry
  renameTitle.value = entry.title
  await nextTick()
  renameInputs.value[0]?.select()
}

async function renameHistory(): Promise<void> {
  const target = renameTarget.value
  if (!target || !canRename.value) return
  const visit = projectLoadSequence
  const baseKey = target.id + ':v' + target.version
  const pinDefault = requestedDiagramId.value === null && defaultDiagramKey.value === baseKey
  renamingDiagramId.value = target.id
  try {
    const saved = await diagramStore.saveDiagram(projectId.value, {
      id: target.id, version: target.version, title: renameTitle.value.trim(),
    })
    if (!saved || visit !== projectLoadSequence) return
    renameTarget.value = null
    if (diagramStore.selectedHistoryKey === saved.id + ':v' + saved.version) {
      await setDiagramRoute(Number(saved.id), saved.version, pinDefault)
    }
  } catch (cause) {
    if (visit !== projectLoadSequence) return
    diagramStore.error = '图 #' + target.id + ' 改名失败，' + (cause instanceof Error ? cause.message : '请重试')
    if ((cause as { status?: number } | null)?.status === 409) {
      staleRename.value = target
      await diagramStore.loadHistoryCatalog(projectId.value)
    }
  } finally {
    if (visit === projectLoadSequence) renamingDiagramId.value = null
  }
}

async function removeHistory(id: string): Promise<void> {
  const project = projectId.value
  const visit = projectLoadSequence
  if (removing.value || diagramStore.dirty || diagramStore.saving || diagramStore.pendingHistoryKey) return
  const version = Math.max(...diagramStore.historyList.filter((item) => item.id === id).map((item) => item.version))
  if (!Number.isSafeInteger(version) || !window.confirm('删除图 #' + id + ' 及其全部保存版本？此操作无法撤销。')) return
  removing.value = true
  try {
    const result = await removeDiagramApi(project, id, version)
    if (visit !== projectLoadSequence || project !== projectId.value) return
    if (!result.deleted || String(result.id) !== id) throw new Error('删除结果与目标图表不符')
    submittedAnalyses.value = submittedAnalyses.value.filter((run) => String(run.diagramId) !== id)
    diagramStore.historyList = diagramStore.historyList.filter((item) => item.id !== id)
    diagramStore.latestHistoryKey = diagramStore.historyList[0]?.historyKey ?? ''
    if (diagramStore.currentDiagram?.id === id) {
      invalidateGenerationState()
      clearFlowHighlights()
      diagramStore.resetForProject(project)
      await setDiagramRoute(null)
      if (visit === projectLoadSequence && project === projectId.value) {
        await diagramStore.fetchDiagram(project)
        defaultDiagramKey.value = diagramStore.selectedHistoryKey
      }
    }
    if (visit === projectLoadSequence && project === projectId.value) await diagramStore.loadHistoryCatalog(project)
  } catch (err) {
    if (visit === projectLoadSequence) routeNotice.value = err instanceof Error ? err.message : '删除失败，请刷新重试'
  } finally {
    if (visit === projectLoadSequence && project === projectId.value) removing.value = false
  }
}

async function handleHistorySelect(event: Event): Promise<void> {
  const select = event.target as HTMLSelectElement
  const key = select.value
  if (!key) return
  const discardDraft = diagramStore.dirty && key !== diagramStore.selectedHistoryKey
  if (discardDraft && !confirmDraftDiscard()) {
    select.value = diagramStore.pendingHistoryKey || diagramStore.selectedHistoryKey
    return
  }
  const operation = diagramStore.selectHistoryVersion(key, discardDraft)
  if (diagramStore.pendingHistoryKey) {
    generationOperation.value += 1
    routeNotice.value = ''
    infoMessage.value = '正在读取所选图表版本…'
  }
  const switched = await operation
  select.value = diagramStore.pendingHistoryKey || diagramStore.selectedHistoryKey
  if (!switched) {
    if (!diagramStore.pendingHistoryKey && diagramStore.error) infoMessage.value = ''
    return
  }
  clearFlowHighlights()
  invalidateGenerationState()
  const diagram = diagramStore.currentDiagram
  if (diagram) {
    await setDiagramRoute(Number(diagram.id), diagram.version)
    const label = (diagramStore.isViewingHistory ? '历史版本（只读）' : '当前版本') + ' 图 #' + diagram.id + ' v' + diagram.version
    infoMessage.value = (discardDraft && !diagramStore.dirty ? '已放弃未保存修改。' : '') + '已切换到' + label
  }
}

function dismissNotice(): void {
  if (routeNotice.value) routeNotice.value = ''
  else if (functionTaskNotice.value) functionTaskNotice.value = ''
  else infoMessage.value = ''
}

function openExport(): void {
  const target = exportTarget.value
  if (!target) return
  exportDialogKey.value = target.key
  exportFeedback.value = ''
  exportVisible.value = true
}

async function handleExport(type: ExportType) {
  const target = dialogExportTarget.value
  if (!target?.code.trim() || exportBusy.value) return
  const canDownload = () => dialogExportTarget.value?.key === target.key && dialogExportTarget.value.code === target.code
  const extension = type === 'markdown' ? 'md' : type
  const fileName = target.baseName + '.' + extension
  exportBusy.value = true
  exportFeedback.value = '正在导出 ' + fileName + '…'
  try {
    if (type === 'markdown') {
      let verified = target
      if (target.draft && diagramStore.baseLocations) {
        exportFeedback.value = '正在核验草稿源码定位…'
        const visit = projectLoadSequence
        await diagramStore.validateDraftMapping(target.code)
        const current = dialogExportTarget.value
        if (!current?.draft || visit !== projectLoadSequence || !canDownload()) {
          exportFeedback.value = '导出目标已变化，请重新导出'
          return
        }
        if (diagramStore.draftCheck !== 'ready') {
          exportFeedback.value = '草稿源码定位核验失败，请重新核验后再导出'
          return
        }
        verified = current
      }
      const proof = '\n## 版本与源码位置\n\n```json\n' + JSON.stringify(verified.proof) + '\n```\n'
      const noLocations = verified.draft && !verified.proof.locations.length
      const note = noLocations ? '\n当前草稿没有已核验的源码定位。\n' : target.draft ? '\n草稿仅列出已核验的调用，未确认的连线不作为源码证据。\n' : ''
      const warning = target.scopeWarning ? '\n' + target.scopeWarning + '\n' : ''
      downloadText('```mermaid\n' + target.code + '\n```\n' + note + warning + proof, fileName, 'text/markdown')
    } else {
      const svg = canvasRef.value?.getSvgElement()
      if (imageExportStatus.value || !svg) {
        exportFeedback.value = imageExportStatus.value || '当前图表未生成可导出的画布'
        return
      }
      if (type === 'svg') {
        downloadText(new XMLSerializer().serializeToString(svg), fileName, 'image/svg+xml')
      } else {
        const downloaded = type === 'png'
          ? await downloadSvgAsPng(svg, fileName, canDownload)
          : await downloadSvgAsPdf(svg, fileName, canDownload)
        if (!downloaded) {
          exportFeedback.value = '导出目标已变化，请重新导出'
          return
        }
      }
    }
    exportFeedback.value = fileName + ' 导出成功' + (type === 'markdown' && target.draft
      && !dialogExportTarget.value?.proof.locations.length ? '，当前草稿没有已核验的源码定位' : '')
  } catch (cause) {
    exportFeedback.value = cause instanceof Error ? cause.message : '导出失败'
  } finally {
    exportBusy.value = false
  }
}

// ==============================================
// 13. 同步代码
// ==============================================
async function handleSync() {
  if (syncPending.value || refreshState.value === 'loading' || currentProject.value?.id !== projectId.value) return
  const target = projectId.value
  const sequence = projectLoadSequence
  const progress = ++progressSequence
  const isCurrent = () => target === projectId.value && sequence === projectLoadSequence
  syncPending.value = true
  infoMessage.value = '正在同步代码…'
  try {
    const result = await projectStore.syncCurrentProject()
    if (!isCurrent()) return
    if (!result) {
      infoMessage.value = '项目尚未加载完成，请稍后再同步'
      return
    }
    if (result.status === 'success') lastSuccessfulSync = progress
    // 同步接口已返回执行结果。补查只用于获取详情，不能阻塞索引刷新或抢占新任务。
    latestProgressOperation = Math.max(progress, latestProgressOperation)
    const showSync = () => isCurrent() && latestProgressOperation === progress
    const summary = result.status === 'failed' ? '同步失败，请重试'
      : result.status === 'success' ? '代码同步已完成' : '同步任务已提交'
    taskStore.record(target, result.taskId, 'sync', result.status, result.progress, summary, [], showSync())
    if (showSync()) infoMessage.value = summary
    await taskStore.loadTask(target, result.taskId, 'sync', showSync)
    if (!showSync()) return
    const task = taskStore.currentTask
    if (task?.taskId === String(result.taskId) && result.status === 'failed') {
      infoMessage.value = task.message || summary
    }
  } catch (cause) {
    if (isCurrent() && latestProgressOperation <= progress) {
      infoMessage.value = cause instanceof Error ? cause.message : '同步失败'
    }
  } finally {
    if (isCurrent()) syncPending.value = false
  }
}

// ==============================================
// 14. 退出登录
// ==============================================
function logout() {
  if (!canLeaveWorkspace()) return
  userStore.logout()
  router.push('/login')
}
                                                    
// ==============================================
// 15. 监听任务状态
// ==============================================
watch(
  // 以成功任务编号去重，补查详情和其他任务的进度变化不应反复刷新。
  () => taskStore.taskHistory.find((task) => task.projectId === projectId.value
    && task.status === 'success' && task.type !== 'diagram')?.taskId,
  (taskId) => { if (taskId) void refreshWorkspace() },
)

async function refreshWorkspace() {
  const sequence = ++refreshSequence
  const visit = projectLoadSequence
  const target = projectId.value
  const isCurrentProject = () => sequence === refreshSequence && visit === projectLoadSequence && target === projectId.value
  refreshState.value = 'loading'
  try {
    await projectStore.fetchProjects()
    if (!isCurrentProject()) return
    await projectStore.selectProject(target)
    if (!isCurrentProject()) return
    const available = new Set(collectLeafPaths(projectStore.fileTree))
    selectedPaths.value = selectedPaths.value.filter((path) => available.has(path))
    await loadFunctions(target)
    if (!isCurrentProject()) return
    refreshState.value = 'ready'
  } catch {
    if (isCurrentProject()) refreshState.value = 'failed'
    return
  }

  // 图表快照缺失不应阻断基于新索引生成。旧图和草稿仍保留在画布上。
  try {
    const diagramId = requestedDiagramId.value
    const version = requestedDiagramVersion.value
    const operation = generationOperation.value
    const canApply = () => isCurrentProject() && operation === generationOperation.value
      && requestedDiagramId.value === diagramId && requestedDiagramVersion.value === version
    await diagramStore.refreshDiagram(target, {
      diagramId,
      version,
      canApply,
    })
    if (diagramId === null && canApply() && defaultDiagramKey.value !== null) {
      defaultDiagramKey.value = diagramStore.selectedHistoryKey
    }
  } catch {
    // 图表仓库单独呈现读取错误。重新核对完整目录以保护可能已删除的原图。
    if (isCurrentProject()) await diagramStore.loadHistoryCatalog(target)
  }
}

// ==============================================
// 15.1 监听项目ID变化（只在项目真正切换时触发，不在初始化时触发）
// ==============================================
watch(
  projectId,
  async (newProjectId, oldProjectId) => {
    // 只有当项目真正切换时（oldProjectId 存在且与 newProjectId 不同）才执行
    if (newProjectId && oldProjectId && newProjectId !== oldProjectId) {
      await handleProjectChange(newProjectId)
    }
  },
)

// ==============================================
watch([requestedDiagramId, requestedDiagramVersion], async ([diagramId, version]) => {
  const targetProjectId = projectId.value
  const sequence = projectLoadSequence
  if (diagramStore.activeProjectId !== targetProjectId || currentProject.value?.id !== targetProjectId) return
  defaultDiagramKey.value = null
  if (diagramId !== null && routeMatchesDiagram.value) {
    diagramStore.cancelOpenDiagram()
    return
  }

  routeNotice.value = ''
  const operation = ++generationOperation.value
  const canApply = () => sequence === projectLoadSequence && targetProjectId === projectId.value
    && requestedDiagramId.value === diagramId && requestedDiagramVersion.value === version
    && operation === generationOperation.value
  try {
    if (await openRouteDiagram(targetProjectId, diagramId, version, canApply)) return
    if (canApply()) routeNotice.value = diagramStore.saving
      ? '请等待当前图表保存完成，再切换版本'
      : diagramStore.dirty ? '请先保存当前编辑，再打开所选图表' : '图表状态已变化，请重新选择版本'
  } catch (error) {
    if (canApply()) routeNotice.value = error instanceof Error ? error.message : '无法打开任务图表'
  }
  if (!canApply()) return

  diagramStore.cancelOpenDiagram()
  const displayed = diagramStore.currentDiagram
  const displayedId = Number(displayed?.id)
  // The previous URL may itself have been awaiting a response.
  await setDiagramRoute(Number.isSafeInteger(displayedId) && displayedId > 0 ? displayedId : null, displayed?.version)
})

// ==============================================
// 16. 拖拽逻辑
// ==============================================
let dragAnimationFrame: number | null = null

function startDrag(type: 'left' | 'bottom' | 'right' | 'source' | 'ai' , event: MouseEvent) {
  isDragging.value = true
  dragType.value = type
  event.preventDefault()
}

function handleDrag(event: MouseEvent) {
  if (!isDragging.value || !dragType.value) return
  if (dragAnimationFrame) cancelAnimationFrame(dragAnimationFrame)

  dragAnimationFrame = requestAnimationFrame(() => {
    if (!isDragging.value || !dragType.value) return

    switch (dragType.value) {
      case 'left':
        leftPanelWidth.value = Math.max(5, Math.min(400, event.clientX))
        break
      case 'bottom': {
        const rect = document.querySelector('.center-column')?.getBoundingClientRect()
        if (rect) bottomPanelHeight.value = Math.max(5, Math.min(400, rect.bottom - event.clientY))
        break
      }
      case 'source': {
        const rect = document.querySelector('.source-panel-wrapper')?.getBoundingClientRect()
        if (rect) {
          sourcePanelWidth.value = Math.max(3, Math.min(500, rect.right - event.clientX))
        }
        break
      }
      case 'ai': {
        const rect = document.querySelector('.ai-panel-wrapper')?.getBoundingClientRect()
        if (rect) {
          aiPanelWidth.value = Math.max(5, Math.min(500, rect.right - event.clientX))
        }
        break
      }
      case 'chat': {
        const rect = document.querySelector('.ai-panel-wrapper')?.getBoundingClientRect()
        if (rect) {
          const headerHeight = 28
          const newHeight = event.clientY - rect.top - headerHeight
          chatPanelHeight.value = Math.max(5, Math.min(300, newHeight))
        }
        break
      }
    }
  })
}

function stopDrag() {
  isDragging.value = false
  dragType.value = null
  if (dragAnimationFrame) {
    cancelAnimationFrame(dragAnimationFrame)
    dragAnimationFrame = null
  }
}


// ==============================================
// 18. 窗口菜单控制
// ==============================================
const showWindowMenu = ref(false)

function restorePanel(panel: 'left' | 'bottom' | 'source' | 'ai') {
  switch (panel) {
    case 'left':
      leftPanelVisible.value = true
      leftPanelWidth.value =250
      break
    case 'bottom':
      bottomPanelVisible.value = true
      bottomPanelHeight.value = 180
      break
    case 'source':
      sourcePanelVisible.value = true
      sourcePanelWidth.value = 200
      break
    case 'ai':
      aiPanelVisible.value = true
      aiPanelWidth.value = 200
      break
  }
  showWindowMenu.value = false
}

// ==============================================
// 19. 生命周期
// ==============================================
onMounted(() => {
  bootstrap()
  document.addEventListener('mousemove', handleDrag)
  document.addEventListener('mouseup', stopDrag)

  // 点击外部关闭窗口菜单
  const handleClickOutside = (e: MouseEvent) => {
    const menu = document.querySelector('.window-menu')
    const btn = document.querySelector('.window-btn')
    if (menu && btn && !menu.contains(e.target as Node) && !btn.contains(e.target as Node)) {
      showWindowMenu.value = false
    }
  }
  document.addEventListener('click', handleClickOutside)
  onBeforeUnmount(() => document.removeEventListener('click', handleClickOutside))
})

onBeforeUnmount(() => {
  stopTrackingAnalyses()
  projectLoadSequence += 1
  taskStore.disconnect()
  taskStore.currentTask = null
  taskStore.taskHistory = []
  diagramStore.dispose()
  document.removeEventListener('mousemove', handleDrag)
  document.removeEventListener('mouseup', stopDrag)
})
</script>

<template>
  <main class="page-shell workspace-page">
    <!-- 顶部标题栏 -->
    <header class="page-card workspace-header">
      <div class="header-left">
        <span class="badge">工作区</span>
        <div>
          <h1>{{ currentProject?.name || '正在加载项目...' }}</h1>
          <p class="muted">
            状态：{{ currentProject ? getProjectStatusLabel(currentProject.status) : '--' }}
            · 最近更新：{{ currentProject ? formatDateTime(currentProject.updatedAt) : '--' }}
          </p>
        </div>
      </div>
      <div class="toolbar header-actions">
        <div class="window-dropdown">
          <button class="btn-secondary window-btn"  @click.stop="showWindowMenu = !showWindowMenu">
            窗口
          </button>
          <div v-if="showWindowMenu" class="window-menu">
            <div class="menu-item" @click="restorePanel('left')">文件树</div>
            <div class="menu-item" @click="restorePanel('bottom')">Mermaid 源码</div>
            <div class="menu-item" @click="restorePanel('source')">源码面板</div>
            <div class="menu-item" @click="restorePanel('ai')">AI指令/任务进度</div>
          </div>
        </div>

        <button class="btn-secondary" @click="router.push('/projects')">项目列表</button>
        <button v-if="userStore.isAdmin" class="btn-secondary" @click="router.push('/admin')">管理员后台</button>
            <button class="btn-secondary" :disabled="syncPending || refreshState === 'loading' || currentProject?.id !== projectId || diagramStore.loading || diagramStore.saving" @click="handleSync">同步代码</button>
        <select
          v-if="diagramStore.historyList.length"
          class="history-select" :disabled="removing"
          aria-label="图表版本"
          :value="diagramStore.pendingHistoryKey || diagramStore.selectedHistoryKey"
          @change="handleHistorySelect"
        >
          <option v-if="!diagramStore.selectedHistoryKey && !diagramStore.pendingHistoryKey" disabled value="">选择图表版本</option>
          <option v-for="item in diagramStore.historyList" :key="item.historyKey" :value="item.historyKey">
            {{ item.historyKey === diagramStore.latestHistoryKey ? '最新' : '历史' }} · 图#{{ item.id }} v{{ item.version }} · {{ diagramTypeLabels[item.type] }} · {{ item.title }} · {{ item.savedAt ? formatDateTime(item.savedAt) : '保存时间未记录' }}
          </option>
        </select>
        <details v-if="managedDiagrams.length" class="manage-diagrams">
          <summary>管理图表</summary>
          <div class="page-card">
            <p v-if="diagramStore.dirty">请先保存草稿。</p>
            <div v-for="entry in managedDiagrams" :key="entry.id" class="diagram-actions">
              <template v-if="renameTarget?.id === entry.id">
                <input
                  ref="renameInputs" v-model="renameTitle" aria-label="图表标题" maxlength="128"
                  :disabled="managementDisabled" @keydown.enter="!$event.isComposing && renameHistory()"
                  @keydown.esc="renameTarget = null"
                />
                <button class="btn-primary" :disabled="!canRename" @click="renameHistory">保存改名</button>
                <button class="btn-secondary" :disabled="diagramStore.saving" @click="renameTarget = null">取消</button>
              </template>
              <template v-else>
                <span :title="entry.title">#{{ entry.id }} v{{ entry.version }} · {{ entry.title }}</span>
                <button
                  class="btn-secondary" :aria-label="'改名图表 #' + entry.id" :disabled="managementDisabled"
                  @click="startRename(entry)"
                >改名</button>
                <button class="btn-secondary" :disabled="managementDisabled" @click="removeHistory(entry.id)">删除图 #{{ entry.id }}</button>
              </template>
            </div>
          </div>
        </details>
        <button class="btn-primary" :disabled="!exportTarget" @click="openExport">导出</button>
        <button class="btn-secondary" @click="logout">退出</button>
      </div>
    </header>

    <div class="workspace-notices">
    <div v-for="run in visibleAnalyses" :key="run.id" class="page-card notice info analysis-task">
        <span>任务 #{{ run.id }} · {{ run.message }}</span>
        <span v-if="run.queryStatus === 'recovering'" role="status">查询中断，正在恢复…</span>
        <template v-else-if="run.queryStatus === 'interrupted'">
          <span role="status">任务状态查询中断</span>
          <button type="button" class="btn-secondary" @click="analysisTrackers.get(run.id)?.retry()">重查任务状态</button>
        </template>
        <RouterLink :to="{ path: '/tasks', query: { taskId: run.id } }">任务中心</RouterLink>
        <RouterLink
          v-if="run.diagramId"
          v-slot="{ href }"
          :to="{ path: '/workspace/' + projectId, query: { diagramId: run.diagramId, ...(run.diagramVersion ? { version: run.diagramVersion } : {}) } }"
          custom
        >
          <a :href="href" @click="handleTaskDiagramLink($event, run.diagramId, run.diagramVersion)">
            打开图表 #{{ run.diagramId }}
          </a>
        </RouterLink>
      </div>

      <div v-if="diagramStore.catalogError" class="page-card notice warning" role="alert">
        {{ diagramStore.catalogError }}
        <button
          class="btn-secondary" aria-label="重试加载历史图表" :disabled="diagramStore.catalogLoading"
          @click="diagramStore.loadHistoryCatalog(projectId)"
        >{{ diagramStore.catalogLoading ? '加载中…' : '重试' }}</button>
      </div>
      <div v-if="refreshState === 'failed'" class="page-card notice warning">
        同步后工作台刷新失败，请重新加载文件与索引后再生成图表。
        <button class="btn-secondary" @click="refreshWorkspace">重试刷新</button>
      </div>
      <div v-if="diagramStore.currentRemoved" class="page-card notice warning">
        原图已被删除，无法保存到原图。当前内容仍可导出。
      </div>
      <div v-else-if="diagramStore.isViewingHistory && diagramStore.currentDiagram" class="page-card notice info">
        <template v-if="diagramStore.dirty">图表已有更新，当前草稿仍可编辑和导出。请先导出草稿，再切换到最新版本。</template>
        <template v-else>历史版本（只读） · 图 #{{ diagramStore.currentDiagram.id }} v{{ diagramStore.currentDiagram.version }}</template>
      </div>
      <template v-if="diagramStore.dirty && diagramStore.baseLocations && !diagramStore.pendingHistoryKey">
        <div v-if="diagramStore.draftCheck === 'pending'" class="page-card notice info" role="status">正在核验草稿源码定位…</div>
        <div v-else-if="diagramStore.draftCheck === 'failed'" class="page-card notice warning" role="alert">
          草稿源码定位核验失败。
          <button type="button" class="btn-secondary" @click="diagramStore.validateDraftMapping(diagramStore.editorContent)">重新核验</button>
        </div>
        <div v-else-if="diagramStore.lostLocations" class="page-card notice warning" role="status">
          当前草稿无法保留 {{ diagramStore.lostLocations }} 处源码定位，保存前请核对节点与连线。
        </div>
      </template>
      <div v-if="noticeVisible && (currentProject?.status === 'outdated' || diagramStore.currentDiagram?.outdated)" class="page-card notice warning">
        <button class="workspace-notices-btn" @click="noticeVisible = false">×</button>
        当前图表已过期，建议重新生成 Mermaid 结果。
      </div>
      <div v-if="scopeWarning && !diagramStore.pendingHistoryKey" class="page-card notice warning" role="status">
        {{ scopeWarning }}
      </div>
      <div v-if="visibleNotice" class="page-card notice info">
        <button class ="workspace-notices-btn" @click="dismissNotice">×</button>
        {{ visibleNotice }}
      </div>
      <div v-if="diagramStore.error" class="page-card notice error">
        <button class="workspace-notices-btn" @click="diagramStore.error = ''">×</button>
        {{ diagramStore.error }}
      </div>
    </div>

    <!-- 主工作区 -->
    <section class="workspace-grid" :class="{ dragging: isDragging }">
      <!-- 左侧文件树 -->
      <div  v-if="leftPanelVisible" class="left-column" :style="{ width: leftPanelWidth + 'px' }" >
        <div class="panel-header">
          <span class="panel-title">文件树</span>
          <button class="panel-toggle" @click="leftPanelVisible = false">×</button>
        </div>
        <FileTree :nodes="projectStore.fileTree" :selected-paths="selectedPaths" @update:selected-paths="selectedPaths = $event" />
        <div class="resizer resizer-right" :class="{ active: dragType === 'left' }" @mousedown="startDrag('left', $event)"></div>
      </div>

      <!-- 中间画布 + 底部编辑器 -->
      <div class="center-column">
        <div v-if="availableFlowSteps.length && !diagramStore.pendingHistoryKey" class="page-card highlight-bar">
          <span class="highlight-title">步骤高亮</span>
          <div class="step-list" aria-label="可选步骤">
            <button
              v-for="step in availableFlowSteps"
              :key="step.id"
              :data-step-id="step.id"
              :aria-pressed="selectedStepIds.includes(step.id)"
              class="btn-secondary step-chip"
              :class="{ active: selectedStepIds.includes(step.id) && step.certain }"
              @click="toggleFlowStep(step)"
            >
              {{ step.label }} <span class="muted">{{ step.certain ? step.location : '未确认' }}</span>
            </button>
          </div>
          <button class="btn-secondary step-chip" :disabled="!selectedStepIds.length" @click="clearFlowHighlights">清除高亮</button>
          <span v-if="highlightSummary" class="highlight-summary">{{ highlightSummary }}</span>
        </div>

        <div class="canvas-area">
          <MermaidCanvas
            ref="canvasRef"
            :code="diagramStore.editorContent"
            :loading="diagramStore.loading || Boolean(diagramStore.pendingHistoryKey)"
            :render-request-key="renderRequestKey"
            :diagram-type="diagramStore.currentDiagram?.type"
            :highlighted-steps="highlightedSteps"
            @object-click="locateDiagramSource"
            @highlight-applied="handleHighlightApplied"
            @flow-steps="handleFlowSteps"
            @pending="handleRenderPending"
            @render-error="handleRenderError"
            @rendered="handleRenderSuccess"
          />
        </div>

        <div v-if="bottomPanelVisible"  class="workspace-bottom" :style="{ height: bottomPanelHeight + 'px' }">
          <div v-if="bottomPanelVisible" class="resizer resizer-bottom" :class="{ active: dragType === 'bottom' }" @mousedown="startDrag('bottom', $event)" ></div>
          <section class="page-card editor-card">
            <div class="editor-header app-panel-title">
              <div>
                <h3 class="section-title">Mermaid 源码</h3>
                <p class="muted">手动修改后实时重绘</p>
              </div>
              <div class="toolbar">
                <button class="panel-toggle" @click="bottomPanelVisible = false">×</button>
                <button class="btn-secondary" @click="canvasRef?.rerender()">重绘</button>
                <button class="btn-primary" :disabled="!diagramStore.currentDiagram || editorReadonly || diagramStore.isViewingHistory || renderFailed || diagramStore.loading || diagramStore.saving || awaitingDraftCheck || !renderCertificate || renderCertificate.code !== diagramStore.editorContent" @click="handleSave">保存</button>
              </div>
            </div>
            <textarea
              :data-current-diagram="diagramStore.currentDiagram?.id" :data-revision="diagramStore.currentDiagram?.codeVersion"
              :readonly="editorReadonly" :value="diagramStore.editorContent"
              @input="!editorReadonly && diagramStore.setEditorContent(($event.target as HTMLTextAreaElement).value)" />
          </section>
        </div>
      </div>

      <!-- 右侧面板 -->
      <div v-if="sourcePanelVisible || aiPanelVisible" class="right-column" >
        <div class="right-panel-container">
          <div v-if="sourcePanelVisible" class="source-panel-wrapper" :style="{ width: sourcePanelWidth + 'px' }">
            <div class="panel-header">
              <span class="panel-title">源码</span>
              <button class="panel-toggle" @click="sourcePanelVisible = false">×</button>
            </div>
            <SourcePanel
              :key="diagramStore.selectedHistoryKey"
              :selected-label="questionSource?.label ?? diagramStore.selectedNode"
              :source="questionSource?.source ?? diagramStore.selectedSource"
              :edited="!questionSource && (diagramStore.dirty || diagramStore.generationMetadata?.generationMode === 'edited')"
            />
            <div v-if="aiPanelVisible" class="resizer resizer-left" :class="{ active: dragType === 'source' }" @mousedown="startDrag('source', $event)" ></div>
          </div>

          <div v-if="aiPanelVisible" class="ai-panel-wrapper" :style="{ width: (aiTool === 'qa' ? Math.max(300, aiPanelWidth) : aiPanelWidth) + 'px' }" >
            <div class="panel-header">
              <nav class="ai-tools" aria-label="工作台工具">
                <button
                  type="button" class="btn-secondary" :aria-pressed="aiTool === 'diagram'"
                  @click="chooseTool('diagram')"
                >图表</button>
                <button
                  type="button" class="btn-secondary" aria-label="源码问答" :aria-pressed="aiTool === 'qa'"
                  @click="chooseTool('qa')"
                >源码问答</button>
              </nav>
              <button class="panel-toggle" @click="aiPanelVisible = false">×</button>
            </div>
            <div class="function-picker">
              <label for="indexed-function">索引函数</label>
              <select
                id="indexed-function" aria-label="索引函数" :value="selectedFunctionId ?? ''"
                :disabled="currentProject?.status !== 'ready'"
                @change="chooseFunction(Number(($event.target as HTMLSelectElement).value) || null)"
              >
                <option value="">项目范围</option>
                <option v-for="item in functions" :key="item.id" :value="item.id">
                  {{ item.name }} · {{ item.filePath }}:{{ item.startLine }}–{{ item.endLine }}
                </option>
              </select>
              <button class="btn-secondary" :disabled="!scenarioSupported || !selectedFunction?.hash || currentProject?.status !== 'ready'" @click="openScenarios">测试场景</button>
              <p v-if="!scenarioSupported" class="muted" role="status">测试场景仅支持 Python 函数，当前函数仍可生成图表。</p>
              <p v-if="functionListError" role="status">{{ functionListError }}</p>
            </div>
            <QuestionPanel
              v-if="aiTool === 'qa'" :key="projectId" :project-id="projectId"
              :ready="currentProject?.id === projectId && currentProject.status === 'ready'"
              :focused-function="selectedFunction" :scope-sequence="functionSelectionSequence"
              @locate="locateQuestionSource" @clear-source="clearQuestionSource"
            />
            <!-- ChatPanel 区域 -->
            <div v-show="aiTool === 'diagram'" class="chat-panel-wrapper" :style="{ height: `${chatPanelHeight}px` }">
              <ChatPanel
                :project-id="projectId"
                :pending="submissionPending" :blocked="refreshState !== 'ready'" :selected-count="selectedPaths.length"
                :current-function="currentProject?.status === 'ready' ? selectedFunction?.name : undefined"
                @generate="handleGenerate"
              />
            </div>
            <!-- ProgressBar 区域 -->
            <div v-show="aiTool === 'diagram'" class="progress-panel-wrapper" :style="{ height: `${progressPanelHeight}px` }">
              <ProgressBar
                :task="taskStore.currentTask" :history="taskStore.taskHistory" :socket-status="taskStore.socketStatus"
                :tracking="!!taskStore.currentTask && analysisTrackers.has(Number(taskStore.currentTask.taskId))"
              />
            </div>
            <div class="resizer resizer-left"  :class="{ active: dragType === 'ai' }" @mousedown="startDrag('ai', $event)"></div>
          </div>
        </div>
      </div>
    </section>

    <!-- 导出弹窗 -->
    <ExportDialog
      :visible="exportVisible"
      :image-export-status="imageExportStatus"
      :target-title="dialogExportTarget?.title"
      :target-version-label="dialogExportTarget?.label"
      :is-history-version="diagramStore.isViewingHistory"
      :draft="dialogExportTarget?.draft"
      :disabled="!dialogExportTarget?.code.trim() || exportBusy"
      :feedback="exportFeedback"
      @close="exportVisible = false"
      @export="handleExport"
    />
  </main>
</template>
<style scoped>
.manage-diagrams { position: relative; cursor: pointer; }
.diagram-actions { display: grid; grid-template-columns: minmax(0, 1fr) auto auto; gap: 6px; align-items: center; width: min(360px, 65vw); }
.diagram-actions span { overflow: hidden; text-overflow: ellipsis; }
.diagram-actions input { min-width: 0; padding: 4px 6px; }
.manage-diagrams > div { position: absolute; right: 0; top: 100%; z-index: 30; display: grid; gap: 6px; padding: 10px; max-height: 45vh; overflow: auto; white-space: nowrap; }

/* 整个工作区最外层页面容器
 * Grid 布局：垂直方向分为三行
 */
.workspace-page {
  display: grid; 
  grid-template-rows: auto auto minmax(0, 1fr); /* 三行：头部自动、通知自动、内容区占满剩余空间 */
  gap: 4px; /* 子元素之间的间距 */
  height: 100%; 
}

/* 工作区顶部标题栏容器 */
.workspace-header {
  padding: 6px 8px; /* 内边距 */
  min-height: var(--titlebar-height); /* 最小高度，使用全局CSS变量 */
  display: flex; /* 弹性布局 */
  justify-content: space-between; /* 左右两端对齐 */
  align-items: center; /* 垂直方向居中 */
  gap: 6px; /* 子元素间距 */
  background: var(--bg-elevated); /* 背景色，使用全局变量 */
}

/* 标题栏左侧内容容器 */
.header-left {
  display: flex; /* 弹性布局 */
  align-items: center; /* 垂直居中 */
  gap: 6px; /* 子元素间距 */
}

/* 页面主标题样式 */
.workspace-header h1 {
  margin: 0; /* 清除默认外边距 */
  font-size: 13px; /* 字体大小 */
  font-weight: 600; /* 字体粗细 */
}

/* 标题栏描述文本样式 */
.workspace-header p {
  margin: 1px 0 0; /* 上边距1px，其余为0 */
  font-size: 10px; /* 字体大小 */
}

/* 通知消息整体容器 */
.workspace-notices {
  display: grid; /* 网格布局 */
  gap: 4px; /* 通知之间的间距 */
}

/* 单条通知公共样式 */
.notice {
  min-height: 22px; /* 最小高度 */
  padding: 4px 6px; /* 内边距 */
  display: flex; /* 弹性布局 */
  align-items: center; /* 垂直居中 */
  font-size: 11px; /* 字体大小 */
}

/* 警告类型通知样式 */
.notice.warning {
  color: var(--notice-info-text); /* 文字颜色 */
  border-color: var(--notice-warning-border); /* 边框颜色 */
}

/* 信息类型通知样式 */
.notice.info {
  color: var(--notice-info-text); /* 文字颜色 */
}

/* 中间工作区布局容器（左+中+右面板） */
.workspace-grid {
  height: 100%; /* 占满父容器高度 */
  min-height: 0; /* 解决flex布局子元素溢出问题 */
  display: flex; /* 弹性布局 */
  gap: 4px; /* 子元素间距 */
  align-items: stretch; /* 子元素高度自动拉伸填充 */
}

/* 拖拽调整大小时的状态样式 */
.workspace-grid.dragging {
  user-select: none; /* 禁止选中页面文字 */
}

/* 拖拽状态下所有元素的鼠标样式 */
.workspace-grid.dragging * {
  cursor: ew-resize !important; /* 强制显示横向拖拽鼠标 */
}

/* 底部拖拽时的鼠标样式 */
.workspace-grid.dragging .resizer-bottom,
.workspace-grid.dragging .resizer-bottom * {
  cursor: ns-resize !important; /* 强制显示纵向拖拽鼠标 */
}

/* 左侧面板 + 右侧面板公共样式 */
.left-column,
.right-column {
  display: flex; /* 弹性布局 */
  flex-direction: column; /* 垂直方向排列 */
  position: relative; /* 相对定位，用于内部绝对定位元素 */
  flex-shrink: 0; /* 不允许宽度被压缩 */
  background: var(--bg-elevated); /* 背景色 */
  border: 1px solid var(--border-color); /* 边框样式 */
  border-radius: 4px; /* 圆角 */
  overflow: hidden; /* 隐藏超出容器的内容 */
  min-height: 0; /* 解决flex溢出问题 */
}

/* 中间画布区域容器 */
.center-column {
  flex: 1; /* 占满剩余宽度 */
  display: flex; /* 弹性布局 */
  flex-direction: column; /* 垂直排列 */
  position: relative; /* 相对定位 */
  overflow: hidden; /* 隐藏溢出内容 */
  min-height: 0; /* 解决flex溢出 */
  /* 动态内边距：底部面板展开时留出空间 */
  padding-bottom: v-bind('bottomPanelVisible ? `${bottomPanelHeight}px` : "0px"');
}

/* 画布展示区域（核心编辑区） */
.canvas-area {
  flex: 1 1 0; /* 可伸缩，占满剩余空间 */
  position: relative; /* 相对定位 */
  background: var(--bg-elevated); /* 背景色 */
  border: 1px solid var(--border-color); /* 边框 */
  border-radius: 4px; /* 圆角 */
  overflow: hidden; /* 隐藏溢出 */
  min-height: 0; /* 解决flex溢出 */
  display: flex; /* 弹性布局 */
  align-items: stretch; /* 高度拉伸 */
  justify-content: stretch; /* 宽度拉伸 */
}

/* 底部面板（日志/输出栏） */
.workspace-bottom {
  position: absolute; /* 绝对定位 */
  bottom: 0; /* 贴紧底部 */
  left: 0; /* 贴紧左侧 */
  right: 0; /* 贴紧右侧 */
  height: v-bind('`${bottomPanelHeight}px`'); /* 动态绑定高度 */
  transition: height 0.2s ease; /* 高度变化平滑过渡 */
  overflow: hidden; /* 隐藏溢出内容 */
  z-index: 5; /* 层级 */
  display: flex; /* 弹性布局 */
  flex-direction: column; /* 垂直排列 */
}

/* 右侧面板内部容器 */
.right-panel-container {
  display: flex; /* 弹性布局 */
  flex-direction: row; /* 水平排列 */
  gap: 4px; /* 子元素间距 */
  height: 100%; /* 占满父容器高度 */
  min-height: 0; /* 解决flex溢出 */
  flex: 1; /* 占满剩余空间 */
}

/* 资源面板 + AI面板外层公共容器 */
.source-panel-wrapper,
.ai-panel-wrapper {
  position: relative; /* 相对定位 */
  flex: none; /* 固定尺寸，不自动伸缩 */
  height: 100%; /* 占满父容器高度 */
}

/* 资源面板内部布局 */
.source-panel-wrapper {
  display: grid; /* 网格布局 */
  grid-template-rows: auto minmax(0, 1fr); /* 两行：头部自动高度，内容区占满剩余 */
  gap: 0; /* 间距为0 */
  min-height: 0; /* 解决flex溢出 */
}

/* AI面板改为 flex column 布局 */
.ai-panel-wrapper {
  display: flex;
  flex-direction: column;
}

/* AI面板头部样式 */
.function-picker {
  display: grid;
  gap: 4px;
  padding: 6px;
}
.function-picker select {
  width: 100%;
  min-width: 0;
}
.function-picker p {
  margin: 0;
  overflow-wrap: anywhere;
}
.ai-panel-wrapper .panel-header {
  flex-shrink: 0; /* 不允许压缩高度 */
}

/* ChatPanel 和 ProgressBar 包装器 */
.chat-panel-wrapper,
.progress-panel-wrapper {
  overflow: hidden;
  min-height: 0;
}

/* 水平拖拽条 */
.resizer-horizontal {
  height: 4px;
  width: 100%;
  cursor: ns-resize;
  background: transparent;
  transition: background-color 0.15s ease;
  flex-shrink: 0;
}

.resizer-horizontal:hover,
.resizer-horizontal.active {
  background-color: var(--accent-color);
}

/* 拖拽时水平拖拽条的鼠标样式 */
.workspace-grid.dragging .resizer-horizontal {
  cursor: ns-resize !important;
}

/* 编辑器卡片容器 */
.editor-card {
  padding: 6px; /* 内边距 */
  display: flex; /* 弹性布局 */
  flex-direction: column; /* 垂直排列 */
  gap: 4px; /* 子元素间距 */
  background: var(--bg-elevated); /* 背景色 */
  height: 100%; /* 占满父容器高度 */
  min-height: 0; /* 解决flex溢出 */
}

/* 编辑器头部 */
.editor-header {
  display: flex; /* 弹性布局 */
  justify-content: space-between; /* 左右两端对齐 */
  align-items: center; /* 垂直居中 */
}

/* 编辑器头部描述文本 */
.editor-header p {
  margin: 1px 0 0; /* 上边距 */
  font-size: 10px; /* 字体大小 */
}

/* 编辑器输入框 */
.editor-card textarea {
  flex: 1 1 0; /* 可伸缩 */
  min-height: 0; /* 解决flex溢出 */
  font-family: Consolas, 'Courier New', monospace; /* 等宽编程字体 */
  resize: none; /* 禁止手动拖拽缩放 */
}

/* 所有面板公共头部样式 */
.panel-header {
  display: flex; /* 弹性布局 */
  align-items: center; /* 垂直居中 */
  justify-content: space-between; /* 左右两端对齐 */
  padding: 4px 6px; /* 内边距 */
  background: var(--bg-elevated); /* 背景色 */
  border-bottom: 1px solid var(--border-color); /* 底部边框 */
  min-height: 24px; /* 最小高度 */
}

/* 面板标题文本 */
.panel-title {
  font-size: 11px; /* 字体大小 */
  font-weight: 500; /* 字体粗细 */
  color: var(--text-muted); /* 文字颜色 */
}

/* 面板折叠/展开按钮 */
.panel-toggle {
  width: 20px; /* 宽度 */
  height: 20px; /* 高度 */
  min-height: 20px; /* 最小高度 */
  padding: 0; /* 无内边距 */
  display: flex; /* 弹性布局 */
  align-items: center; /* 垂直居中 */
  justify-content: center; /* 水平居中 */
  background: transparent; /* 透明背景 */
  border: none; /* 无边框 */
  color: var(--text-muted); /* 图标颜色 */
  cursor: pointer; /* 鼠标手势 */
  font-size: 14px; /* 字体/图标大小 */
  line-height: 1; /* 行高 */
  border-radius: 2px; /* 圆角 */
}

/* 面板按钮悬浮效果 */
.panel-toggle:hover {
  background: var(--bg-hover); /* 悬浮背景色 */
  color: var(--text-primary); /* 悬浮文字颜色 */
}
.workspace-notices-btn {
  background: transparent; /* 透明背景 */
  border: none; /* 无边框 */
  color: var(--text-muted); /* 图标颜色 */
  cursor: pointer; /* 鼠标手势 */
  font-size: 14px; /* 字体/图标大小 */
  line-height: 1; /* 行高 */
  padding: 0; /* 无内边距 */
}




/* 拖拽调整大小手柄（通用） */
.resizer {
  position: absolute; /* 绝对定位 */
  z-index: 10; /* 层级最高 */
  top: 0; /* 贴紧顶部 */
  bottom: 0; /* 贴紧底部 */
  width: 4px; /* 宽度 */
  cursor: col-resize; /* 鼠标手势 */
  transition: background-color 0.15s ease; /* 背景色过渡动画 */
  background: transparent; /* 默认透明 */
}

/* 拖拽手柄悬浮/激活状态 */
.resizer:hover,
.resizer.active {
  background-color: var(--accent-color); /* 高亮背景色 */
}

/* 右侧拖拽手柄 */
.resizer-right {
  width: 4px; /* 宽度 */
  height: 100%; /* 高度铺满 */
  right: 0; /* 贴紧右侧 */
  top: 0; /* 贴紧顶部 */
  cursor: ew-resize; /* 横向拖拽鼠标 */
}

/* 左侧拖拽手柄 */
.resizer-left {
  width: 4px; /* 宽度 */
  height: 100%; /* 高度铺满 */
  left: 0; /* 贴紧左侧 */
  top: 0; /* 贴紧顶部 */
  cursor: ew-resize; /* 横向拖拽鼠标 */
}

/* 底部拖拽手柄 */
.resizer-bottom {
  height: 4px; /* 高度 */
  width: 100%; /* 宽度铺满 */
  bottom: 0; /* 贴紧底部 */
  left: 0; /* 贴紧左侧 */
  cursor: ns-resize; /* 纵向拖拽鼠标 */
  z-index: 9999; /* 确保在所有元素之上 */
}

/* 窗口下拉菜单容器 */
.window-dropdown {
  position: relative; /* 相对定位 */
  display: inline-block; /* 行内块元素 */
}

/* 窗口菜单按钮 */
.window-btn {
  padding: 4px 10px; /* 内边距 */
  display: flex; /* 弹性布局 */
  align-items: center; /* 垂直居中 */
  gap: 4px; /* 子元素间距 */
}

/* 下拉菜单面板 */
.window-menu {
  position: absolute; /* 绝对定位 */
  top: 100%; /* 显示在按钮下方 */
  left: 0; /* 贴紧左侧 */
  margin-top: 2px; /* 上边距 */
  background: var(--bg-elevated); /* 背景色 */
  border: 1px solid var(--border-color); /* 边框 */
  border-radius: 4px; /* 圆角 */
  box-shadow: var(--shadow-dropdown); /* 阴影 */
  z-index: 100; /* 最高层级 */
  min-width: 160px; /* 最小宽度 */
  padding: 4px 0; /* 上下内边距 */
}

/* 下拉菜单项 */
.menu-item {
  padding: 6px 16px; /* 内边距 */
  cursor: pointer; /* 鼠标手势 */
  font-size: 13px; /* 字体大小 */
  color: var(--text-primary); /* 文字颜色 */
}

/* 菜单项悬浮效果 */
.menu-item:hover {
  background: var(--bg-hover); /* 悬浮背景色 */
}

/* ==================== 响应式适配 ==================== */
/* 屏幕宽度 ≤1440px 时 */
@media (max-width: 1440px) {
  .workspace-bottom {
    grid-template-columns: minmax(0, 1fr) 240px; /* 底部面板布局调整 */
  }
}

/* 屏幕宽度 ≤1280px 时（平板/小屏电脑） */
@media (max-width: 1280px) {
  .workspace-page {
    grid-template-rows: auto auto auto; /* 页面布局改为三行自动高度 */
  }
  .workspace-grid {
    flex-direction: column; /* 面板改为垂直排列 */
  }
  .left-column,
  .right-column {
    width: 100% !important; /* 左右面板宽度铺满屏幕 */
  }
  .center-column {
    min-height: 360px; /* 中间区域最小高度 */
  }
  .resizer {
    display: none; /* 隐藏拖拽手柄 */
  }
}

/* 屏幕宽度 ≤960px 时（手机横屏/小平板） */
@media (max-width: 960px) {
  .workspace-header {
    flex-direction: column; /* 头部改为垂直排列 */
    align-items: stretch; /* 宽度拉伸铺满 */
  }
}
.highlight-bar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 4px;
  padding: 4px 8px;
  margin-bottom: 4px;
  font-size: 11px;
}

.step-list {
  display: flex;
  flex-wrap: wrap;
  gap: 4px;
  max-height: 84px;
  overflow-y: auto;
  width: 100%;
}

.highlight-title {
  font-weight: 600;
  color: var(--muted);
}

.step-chip {
  padding: 2px 6px;
  font-size: 11px;
}

.step-chip.active {
  background: #fff3cd;
  border-color: #d97706;
  color: #92400e;
  font-weight: 600;
}

.highlight-summary {
  color: #b45309;
  font-size: 11px;
  margin-left: 4px;
}
.history-select {
  max-width: 160px;
  height: 26px;
  font-size: 11px;
  padding: 0 4px;
}
</style>
