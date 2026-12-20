import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { computed, defineComponent, h, nextTick, reactive, watch } from 'vue'
import ExportDialog from '@/components/ExportDialog.vue'
import { downloadText } from '@/utils/download'
import WorkspaceView from '@/views/WorkspaceView.vue'
import ProjectListView from '@/views/ProjectListView.vue'
import { useUserStore } from '@/stores/userStore'
import { useDiagramStore } from '@/stores/diagramStore'
import { useProjectStore } from '@/stores/projectStore'
import { useTaskStore } from '@/stores/taskStore'

const projectApi = vi.hoisted(() => ({
  fetchProjectsApi: vi.fn(), fetchProjectApi: vi.fn(), fetchProjectTreeApi: vi.fn(),
  createProjectApi: vi.fn(), updateProjectApi: vi.fn(), deleteProjectApi: vi.fn(),
  parseProjectApi: vi.fn(), syncProjectApi: vi.fn(), fetchTaskApi: vi.fn(),
}))
const diagramApi = vi.hoisted(() => ({ fetchDiagramApi: vi.fn(), fetchDiagramByIdApi: vi.fn(), fetchDiagramVersionApi: vi.fn(), submitDiagramAnalysisApi: vi.fn(), generateDiagramApi: vi.fn(), saveDiagramApi: vi.fn(), shareDiagramApi: vi.fn() }))
const workbenchApi = vi.hoisted(() => ({ fetchFunctionsApi: vi.fn(), fetchDiagramVersionsApi: vi.fn() }))
const qaApi = vi.hoisted(() => ({ askProjectApi: vi.fn(), fetchQuestionApi: vi.fn(), fetchQuestionHistoryApi: vi.fn() }))
const navigation = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn(), leave: vi.fn(), update: vi.fn() }))
const routeState = reactive({ params: { projectId: '1' }, query: {} as Record<string, string> })
vi.mock('@/api/project', () => projectApi)
vi.mock('@/api/diagram', () => diagramApi)
vi.mock('@/api/workbench', () => workbenchApi)
vi.mock('@/api/qa', () => qaApi)
vi.mock('@/api/http', () => ({ setAuthInvalidationHandler: vi.fn(), requestData: vi.fn() }))
vi.mock('vue-router', () => ({
  useRoute: () => routeState, useRouter: () => navigation,
  onBeforeRouteLeave: navigation.leave, onBeforeRouteUpdate: navigation.update,
}))
vi.mock('@/utils/download', () => ({ downloadSvgAsPdf: vi.fn(), downloadSvgAsPng: vi.fn(), downloadText: vi.fn() }))

const project = { id: '1', name: 'Project 1', fileCount: 1, sourceType: 'zip', status: 'ready', diagramCount: 1, createdAt: '', updatedAt: '' }
const original = {
  id: 'd1', projectId: '1', title: 'Original', type: 'flowchart',
  mermaidCode: 'flowchart TD\nA-->B', version: 1, outdated: false, updatedAt: '', sourceMap: {},
  generationMetadata: { generationMode: 'structural_fallback', qualityStatus: 'fallback', reason: 'LLM 未启用' },
}

const CanvasStub = defineComponent({
  props: { code: { type: String, default: '' }, loading: Boolean, renderRequestKey: { type: Number, default: 0 } }, emits: ['pending', 'rendered'],
  setup(props, { emit, expose }) {
    let sequence = 0
    watch(() => [props.code, props.renderRequestKey], async () => {
      await nextTick()
      const event = { requestKey: props.renderRequestKey, code: props.code, sequence: ++sequence }
      emit('pending', { ...event, status: 'pending' })
      if (props.code) emit('rendered', { ...event, status: 'success' })
    }, { immediate: true })
    expose({ rerender: () => emit('rendered', { requestKey: props.renderRequestKey, code: props.code, sequence: ++sequence, status: 'success' }), getSvgElement: () => null })
    return () => h('div', { 'data-canvas': true }, String(props.code))
  },

})

const RouterLinkStub = {
  props: { to: { type: Object, required: true }, custom: Boolean },
  template: '<slot v-if="custom" :href="href" /><a v-else :href="href" @click.prevent="navigate"><slot /></a>',
  setup(props: { to: { path: string; query: Record<string, string> } }) {
    const queryString = () => new URLSearchParams(props.to.query)
    return {
      href: computed(() => props.to.path + '?' + queryString().toString()),
      navigate: () => {
        if (props.to.path.startsWith('/workspace/')) routeState.query = Object.fromEntries(queryString())
      },
    }
  },
}

const mounted: Array<{ unmount: () => void }> = []
function workspace() {
  const wrapper = mount(WorkspaceView, { global: { stubs: { MermaidCanvas: CanvasStub, RouterLink: RouterLinkStub } } })
  mounted.push(wrapper)
  return wrapper
}

function projectList() {
  const wrapper = mount(ProjectListView, { global: { stubs: { RouterLink: { template: '<a><slot /></a>' } } } })
  mounted.push(wrapper)
  return wrapper
}

describe('review: visible workflow evidence', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    setActivePinia(createPinia())
    routeState.params.projectId = '1'
    routeState.query = {}
    navigation.replace.mockImplementation(async ({ query }) => { routeState.query = query })
    navigation.push.mockImplementation(async (location) => { if (location.query) routeState.query = location.query })
    projectApi.fetchProjectsApi.mockResolvedValue({ list: [project], pagination: { page: 1, pageSize: 10, total: 1 } })
    projectApi.fetchProjectApi.mockResolvedValue(project)
    projectApi.fetchProjectTreeApi.mockResolvedValue([{ id: 'f1', type: 'file', name: 'a.py', path: 'a.py' }])
    diagramApi.fetchDiagramApi.mockResolvedValue(original)
    diagramApi.submitDiagramAnalysisApi.mockReset()
    workbenchApi.fetchFunctionsApi.mockReset().mockResolvedValue([])
    workbenchApi.fetchDiagramVersionsApi.mockReset().mockResolvedValue([])
    qaApi.fetchQuestionHistoryApi.mockReset().mockResolvedValue([])
    qaApi.askProjectApi.mockReset()
    useUserStore().hydrate = vi.fn().mockResolvedValue(true)
  })
  afterEach(() => { mounted.splice(0).forEach((wrapper) => wrapper.unmount()); vi.restoreAllMocks() })

  it.each(['tree', 'latest'])('keeps the selected history while initialization waits for %s', async (delay) => {
    const v1 = { ...original, id: '41', title: 'Historical', mermaidCode: 'flowchart TD\nA-->Old', version: 1 }
    const v2 = { ...v1, mermaidCode: 'flowchart TD\nA-->Default', version: 2 }
    const summaries = [v2, v1].map(({ id, title, type, version }) => ({ id, title, type, version, savedAt: '' }))
    let complete!: (value: unknown) => void
    const blocked = new Promise((resolve) => { complete = resolve })
    if (delay === 'tree') projectApi.fetchProjectTreeApi.mockReturnValueOnce(blocked)
    else diagramApi.fetchDiagramApi.mockReturnValueOnce(blocked)
    workbenchApi.fetchDiagramVersionsApi.mockResolvedValue(summaries)
    diagramApi.fetchDiagramVersionApi.mockResolvedValue(v1)
    const wrapper = workspace()
    await flushPromises()
    await wrapper.get('[aria-label="图表版本"]').setValue('41:v1')
    await flushPromises()
    complete(delay === 'tree' ? [] : { ...v2, versions: summaries })
    await flushPromises()
    expect(wrapper.get('[data-canvas]').text()).toBe(v1.mermaidCode)
    expect(wrapper.get('.editor-card textarea').attributes('readonly')).toBeDefined()
    expect(routeState.query).toEqual({ diagramId: '41', version: '1' })
    expect((wrapper.get('[aria-label="图表版本"]').element as HTMLSelectElement).value).toBe('41:v1')
    expect(diagramApi.fetchDiagramApi).toHaveBeenCalledTimes(delay === 'tree' ? 0 : 1)
  })

  it.each(['success', 'failure', 'failed-task', 'return'])('isolates function-scoped diagram submissions (%s)', async (late) => {
    const functions = [
      { id: 11, name: 'check', filePath: 'auth.py', startLine: 1, endLine: 2, sourceRevision: 'A' },
      { id: 12, name: 'check', filePath: 'admin.py', startLine: 3, endLine: 4, sourceRevision: 'A' },
    ]
    workbenchApi.fetchFunctionsApi.mockResolvedValue(functions)
    let oldResolve!: (value: number) => void
    let oldReject!: (reason: Error) => void
    let newResolve!: (value: number) => void
    diagramApi.submitDiagramAnalysisApi.mockReset()
      .mockImplementationOnce(() => new Promise<number>((resolve, reject) => { oldResolve = resolve; oldReject = reject }))
      .mockImplementationOnce(() => new Promise<number>((resolve) => { newResolve = resolve }))
    const final = { ...original, id: '42', title: 'Admin result', codeVersion: 'A' }
    diagramApi.fetchDiagramByIdApi.mockResolvedValue(final)
    projectApi.fetchTaskApi.mockImplementation(async (id) => ({
      id: Number(id), project_id: 1, task_type: 'diagram', status: 'success', progress: 100, diagram_id: Number(id) === 21 ? 41 : 42,
      result_json: { diagram_version: 1, code_version: 'A', analysis_scope: {
        kind: 'function', paths: [Number(id) === 21 ? 'auth.py' : 'admin.py'],
        function: { id: Number(id) === 21 ? 11 : 12, path: Number(id) === 21 ? 'auth.py' : 'admin.py' },
      } },
    }))
    const wrapper = workspace()
    await flushPromises()
    const selector = wrapper.get('[aria-label="索引函数"]')
    const generate = () => wrapper.findAll('button').find((button) => button.text() === '生成当前函数图')!
    await selector.setValue('11')
    await generate().trigger('click')
    let resolveFailedTask: ((value: unknown) => void) | undefined
    if (late === 'failed-task') {
      projectApi.fetchTaskApi.mockReturnValueOnce(new Promise((resolve) => { resolveFailedTask = resolve }))
      oldReject(Object.assign(new Error('旧请求失败'), { taskId: 21 }))
      await flushPromises()
      expect(projectApi.fetchTaskApi).toHaveBeenCalledWith('21')
    }
    await selector.setValue('12')
    if (late === 'return') {
      await selector.setValue('11')
      oldResolve(21)
      await flushPromises()
      expect(useDiagramStore().currentDiagram?.id).toBe(original.id)
      return
    }
    await generate().trigger('click')
    expect(diagramApi.submitDiagramAnalysisApi).toHaveBeenLastCalledWith('1', expect.objectContaining({
      functionId: 12, sourceRevision: 'A', selectedPaths: ['admin.py'],
    }))
    if (late === 'failed-task') {
      resolveFailedTask?.({ id: 21, project_id: 1, task_type: 'diagram', status: 'failed', progress: 100, message: '旧任务详情失败' })
      await flushPromises()
      expect(useTaskStore().currentTask?.taskId).not.toBe('21')
      expect(wrapper.get('.progress-header').text()).not.toContain('执行失败')
      expect(wrapper.get('.notice.info').text()).not.toContain('旧任务详情失败')
      expect(wrapper.get('.timeline [data-task-id="21"]').text()).toContain('旧任务详情失败')
    }
    if (late === 'failure') {
      oldReject(new Error('旧请求失败'))
      await flushPromises()
      expect(wrapper.text()).not.toContain('旧请求失败')
      expect(wrapper.findAll('.chat-actions button').every((button) => button.attributes('disabled') !== undefined)).toBe(true)
    }
    newResolve(22)
    await flushPromises()
    if (late === 'success') {
      oldResolve(21)
      await flushPromises()
    }
    expect(useDiagramStore().currentDiagram?.id).toBe('42')
    expect(routeState.query).toEqual({ diagramId: '42', version: '1' })
  })

  it('keeps a late function answer in history without replacing the active answer or its evidence', async () => {
    const functions = [
      { id: 11, name: 'check', filePath: 'auth.py', startLine: 1, endLine: 2, sourceRevision: 'A' },
      { id: 12, name: 'check', filePath: 'admin.py', startLine: 3, endLine: 4, sourceRevision: 'A' },
    ]
    workbenchApi.fetchFunctionsApi.mockResolvedValue(functions)
    let complete!: (value: unknown) => void
    qaApi.askProjectApi.mockReturnValueOnce(new Promise((resolve) => { complete = resolve }))
    const response = { id: 2, project_id: 1, question: '管理员问题', answer: '管理员答案', status: 'answered',
      reason: null, source_revision: 'A', created_at: '2026-12-08T12:00:00Z',
      evidence: [{ id: 1, file: 'admin.py', start_line: 3, end_line: 4, content: 'def check():\n    return "admin"', revision: 'A' }],
    }
    qaApi.askProjectApi.mockResolvedValueOnce(response)
    const wrapper = workspace()
    await flushPromises()
    await wrapper.get('[aria-label="源码问答"]').trigger('click')
    const selector = wrapper.get('[aria-label="索引函数"]')
    const input = wrapper.get('[aria-label="问答问题"]')
    await selector.setValue('11')
    await input.setValue('身份问题')
    await wrapper.get('form[aria-label="源码问答"]').trigger('submit')
    await selector.setValue('12')
    await input.setValue('管理员问题')
    await wrapper.get('form[aria-label="源码问答"]').trigger('submit')
    await flushPromises()
    complete({ ...response, id: 1, question: '身份问题', answer: '身份答案', evidence: [] })
    await flushPromises()
    expect(wrapper.get('.qa-response').text()).toContain('管理员答案')
    expect(wrapper.get('.qa-history').text()).toContain('身份问题')
    await wrapper.get('.qa-response button').trigger('click')
    expect(wrapper.get('.source-panel').text()).toContain('admin.py')
    expect(wrapper.get('.source-panel').text()).toContain('第 3 - 4 行')
    expect(wrapper.get('.source-panel').text()).toContain('版本：A')
  })

  it.each(['cancel', 'load error', 'discard', 'save error', 'saved load error'])(
    'keeps task chart navigation and draft state together (%s)', async (outcome) => {
      const b = { ...original, id: '42' }
      const a = { ...original, id: '41', mermaidCode: 'flowchart TD\\nA-->TaskA' }
      const draft = 'flowchart TD\\nA-->DraftB'
      routeState.query = { diagramId: b.id, version: '1' }
      diagramApi.submitDiagramAnalysisApi.mockResolvedValue(9)
      diagramApi.fetchDiagramByIdApi.mockResolvedValue(b)
      let finish!: (value: unknown) => void
      projectApi.fetchTaskApi.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
      const wrapper = workspace()
      await flushPromises()
      await wrapper.findAll('button').find((button) => button.text() === '生成图表')!.trigger('click')
      await flushPromises()
      await wrapper.get('.editor-card textarea').setValue(draft)
      await flushPromises()
      finish({ id: 9, project_id: 1, task_type: 'diagram', status: 'success', progress: 100, diagram_id: 41,
        result_json: { diagram_version: 1 } })
      await flushPromises()
      if (outcome.startsWith('save')) {
        if (outcome === 'save error') diagramApi.saveDiagramApi.mockRejectedValueOnce(new Error('保存未成功'))
        else diagramApi.saveDiagramApi.mockResolvedValueOnce({ ...b, version: 2, mermaidCode: draft })
        await wrapper.findAll('button').find((button) => button.text() === '保存')!.trigger('click')
        await flushPromises()
      }
      const confirm = vi.spyOn(window, 'confirm').mockReturnValue(outcome !== 'cancel' && outcome !== 'save error')
      diagramApi.fetchDiagramByIdApi.mockReset()
      if (outcome.includes('load error')) diagramApi.fetchDiagramByIdApi.mockRejectedValue(new Error('目标图表加载失败'))
      else diagramApi.fetchDiagramByIdApi.mockResolvedValue(a)
      await wrapper.get('.analysis-task a[href*="diagramId"]').trigger('click')
      await flushPromises()

      const diagrams = useDiagramStore()
      const changed = outcome === 'discard'
      const saved = outcome === 'saved load error'
      expect(routeState.query).toEqual({ diagramId: changed ? '41' : '42', version: saved ? '2' : '1' })
      expect(diagrams.selectedHistoryKey).toBe(changed ? '41:v1' : saved ? '42:v2' : '42:v1')
      expect(diagrams.editorContent).toBe(changed ? a.mermaidCode : draft)
      expect(diagrams.dirty).toBe(!changed && !saved)
      expect(confirm).toHaveBeenCalledTimes(saved ? 0 : 1)
      expect(diagramApi.fetchDiagramByIdApi).toHaveBeenCalledTimes(['cancel', 'save error'].includes(outcome) ? 0 : 1)
      if (outcome.includes('load error')) expect(wrapper.text()).toContain('目标图表加载失败')
    },
  )

  it.each([
    { terminal: 'success', next: 'idle' },
    { terminal: 'failed', next: 'another' },
    { terminal: 'timeout', next: 'return' },
  ])('isolates delayed task progress ($terminal, $next)', async ({ terminal, next }) => {
    workbenchApi.fetchFunctionsApi.mockResolvedValue([
      { id: 11, name: 'check', filePath: 'auth.py', startLine: 1, endLine: 2, sourceRevision: 'A' },
      { id: 12, name: 'check', filePath: 'admin.py', startLine: 3, endLine: 4, sourceRevision: 'A' },
    ])
    diagramApi.submitDiagramAnalysisApi.mockResolvedValueOnce(21).mockResolvedValueOnce(22)
    let oldTask!: (value: unknown) => void
    projectApi.fetchTaskApi.mockReset()
      .mockReturnValueOnce(new Promise((resolve) => { oldTask = resolve }))
      .mockReturnValueOnce(new Promise(() => {}))
    const wrapper = workspace()
    await flushPromises()
    const selector = wrapper.get('[aria-label="索引函数"]')
    const generate = () => wrapper.findAll('button').find((button) => button.text() === '生成当前函数图')!
    await selector.setValue('11')
    await generate().trigger('click')
    await flushPromises()
    expect(useTaskStore().currentTask?.taskId).toBe('21')
    expect(wrapper.get('.progress-header').text()).toContain('等待执行')
    await selector.setValue('12')
    expect(wrapper.get('.progress-header').text()).not.toContain('等待执行')
    if (next === 'another') {
      await generate().trigger('click')
      await flushPromises()
    } else if (next === 'return') await selector.setValue('11')
    const status = terminal === 'success' ? 'success' : 'failed'
    oldTask({ id: 21, project_id: 1, task_type: 'diagram', status, stage: terminal,
      progress: 100, message: 'A ' + terminal, diagram_id: terminal === 'success' ? 41 : null,
      result_json: { diagram_version: 1, code_version: 'A',
        analysis_scope: { function: { id: 11, path: 'auth.py' } } },
    })
    await flushPromises()
    const tasks = useTaskStore()
    expect(tasks.currentTask?.taskId ?? null).toBe(next === 'another' ? '22' : null)
    expect(tasks.taskHistory.filter((item) => item.taskId === '21')).toEqual([
      expect.objectContaining({ status: status === 'failed' ? 'error' : 'success', progress: 100, message: 'A ' + terminal }),
    ])
    expect(wrapper.findAll('.analysis-task').some((card) => card.text().includes('A ' + terminal))).toBe(true)
    expect(useDiagramStore().currentDiagram?.id).toBe(original.id)
    expect(routeState.query).toEqual({})
  })

  it.each(['insufficient_evidence', 'failed', 'history', 'leave'])(
    'clears the old evidence before changing question selection (%s)', async (next) => {
      const old = { id: 33, project_id: 1, question: '上一条有依据', answer: '找到依据', status: 'answered',
        reason: null, source_revision: 'old-revision', created_at: '2026-12-08T12:00:00Z',
        evidence: [{ id: 1, file: 'admin.py', start_line: 6, end_line: 6, content: "return 'admin-role'" }],
      }
      const another = { ...old, id: 34, question: '另一条历史记录', evidence: [], status: 'insufficient_evidence' }
      qaApi.askProjectApi.mockResolvedValueOnce(old)
      qaApi.fetchQuestionHistoryApi.mockResolvedValueOnce([another])
      const wrapper = workspace()
      await flushPromises()
      await wrapper.get('[aria-label="源码问答"]').trigger('click')
      const submit = async (text: string) => {
        await wrapper.get('[aria-label="问答问题"]').setValue(text)
        await wrapper.get('form[aria-label="源码问答"]').trigger('submit')
        await flushPromises()
      }
      await submit(old.question)
      await wrapper.get('.qa-response button').trigger('click')
      expect(wrapper.get('.source-panel').text()).toContain("return 'admin-role'")
      expect(wrapper.get('.source-panel').text()).toContain('old-revision')
      let finish!: (value: unknown) => void
      const pending = new Promise((resolve) => { finish = resolve })
      if (next === 'leave') {
        await wrapper.findAll('button').find((button) => button.text() === '图表')!.trigger('click')
      } else if (next === 'history') {
        qaApi.fetchQuestionApi.mockReturnValueOnce(pending)
        await wrapper.findAll('.qa-history button').find((button) => button.text() === another.question)!.trigger('click')
      } else {
        qaApi.askProjectApi.mockReturnValueOnce(pending)
        await submit('新的有效问题')
      }
      expect(wrapper.get('.source-panel').text()).not.toContain('admin-role')
      if (next === 'leave') return
      finish({ ...another, status: next === 'failed' ? 'failed' : 'insufficient_evidence' })
      await flushPromises()
      expect(wrapper.get('.source-panel').text()).not.toContain('admin-role')
      qaApi.fetchQuestionApi.mockResolvedValueOnce(old)
      await wrapper.findAll('.qa-history button').find((button) => button.text() === old.question)!.trigger('click')
      await flushPromises()
      await wrapper.get('.qa-response button').trigger('click')
      expect(wrapper.get('.source-panel').text()).toContain("return 'admin-role'")
    },
  )

  it('C16: failed sync displays failure and the real reason', async () => {
    projectApi.syncProjectApi.mockResolvedValue({ task_id: 7, status: 'failed', progress: 100 })
    projectApi.fetchTaskApi.mockResolvedValue({ id: 7, project_id: 1, task_type: 'sync', status: 'failed', progress: 100, message: 'ZIP 文件不存在', created_at: '' })
    const wrapper = workspace()
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '同步代码')!.trigger('click')
    await flushPromises()
    expect(useProjectStore().currentProject?.status).toBe('error')
    expect(useTaskStore().currentTask?.status).toBe('error')
    expect(wrapper.get('.notice.info').text()).toContain('ZIP 文件不存在')
    expect(wrapper.get('.progress-card').text()).toContain('100%')
    expect(wrapper.get('.progress-card').text()).toContain('执行失败')
  })

  it.each([false, true])('keeps a task-opened chart when sync completes (outdated=%s)', async (outdated) => {
    const pinned = { ...original, id: '41', mermaidCode: 'flowchart TD\nA-->First' }
    const latest = { ...original, id: '42', mermaidCode: 'flowchart TD\nA-->Latest', outdated }
    const versions = [latest, pinned].map(({ id, title, type, version }) => ({ id, title, type, version, savedAt: '' }))
    routeState.query = { diagramId: pinned.id, version: '1' }
    diagramApi.fetchDiagramByIdApi.mockResolvedValue({ ...pinned, versions })
    diagramApi.fetchDiagramVersionApi.mockResolvedValue({ ...pinned, outdated })
    diagramApi.fetchDiagramApi.mockResolvedValue({ ...latest, versions })
    projectApi.syncProjectApi.mockResolvedValue({ task_id: 7, status: 'success', progress: 100 })
    projectApi.fetchTaskApi.mockResolvedValue({ id: 7, project_id: 1, task_type: 'sync', status: 'success', progress: 100 })
    const wrapper = workspace()
    await flushPromises()
    expect(wrapper.get('[data-canvas]').text()).toBe(pinned.mermaidCode)
    await wrapper.findAll('button').find((button) => button.text() === '同步代码')!.trigger('click')
    await flushPromises()

    const diagrams = useDiagramStore()
    expect(routeState.query).toEqual({ diagramId: pinned.id, version: '1' })
    expect(diagrams.selectedHistoryKey).toBe('41:v1')
    expect(diagrams.currentDiagram?.outdated).toBe(outdated)
    expect(diagrams.historyList.map((entry) => entry.historyKey)).toEqual(['42:v1', '41:v1'])
    expect(wrapper.get('[data-canvas]').text()).toBe(pinned.mermaidCode)
  })

  it('drops the pinned refresh when the user selects another chart during sync', async () => {
    const pinned = { ...original, id: '41', mermaidCode: 'flowchart TD\nA-->First' }
    const latest = { ...original, id: '42', mermaidCode: 'flowchart TD\nA-->Latest' }
    const versions = [latest, pinned].map(({ id, title, type, version }) => ({ id, title, type, version, savedAt: '' }))
    routeState.query = { diagramId: pinned.id, version: '1' }
    diagramApi.fetchDiagramByIdApi.mockResolvedValue({ ...pinned, versions })
    diagramApi.fetchDiagramApi.mockResolvedValue({ ...latest, versions })
    let resolvePinned!: (diagram: typeof pinned) => void
    const pendingPinned = new Promise<typeof pinned>((resolve) => { resolvePinned = resolve })
    diagramApi.fetchDiagramVersionApi.mockImplementation(async (_project, id) => id === pinned.id ? pendingPinned : latest)
    projectApi.syncProjectApi.mockResolvedValue({ task_id: 7, status: 'success', progress: 100 })
    projectApi.fetchTaskApi.mockResolvedValue({ id: 7, project_id: 1, task_type: 'sync', status: 'success', progress: 100 })
    const wrapper = workspace()
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '同步代码')!.trigger('click')
    await flushPromises()
    expect(diagramApi.fetchDiagramVersionApi).toHaveBeenCalledWith('1', '41', 1)
    await wrapper.get('.history-select').setValue('42:v1')
    await flushPromises()
    resolvePinned({ ...pinned, outdated: true })
    await flushPromises()
    expect(routeState.query).toEqual({ diagramId: latest.id, version: '1' })
    expect(useDiagramStore().selectedHistoryKey).toBe('42:v1')
    expect(wrapper.get('[data-canvas]').text()).toBe(latest.mermaidCode)
  })

  it('does not replace an approved task-center navigation before unmount', async () => {
    let finish!: (task: unknown) => void
    diagramApi.submitDiagramAnalysisApi.mockResolvedValue(8)
    projectApi.fetchTaskApi.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    const wrapper = workspace()
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '生成图表')!.trigger('click')
    await flushPromises()
    expect(wrapper.get('.analysis-task').text()).toContain('任务 #8')
    const guard = navigation.leave.mock.lastCall?.[0]
    expect(guard({ path: '/tasks' })).toBe(true)
    navigation.replace.mockClear()
    finish({ id: 8, project_id: 1, task_type: 'diagram', status: 'success', progress: 100, diagram_id: 42 })
    await flushPromises()
    expect(diagramApi.fetchDiagramByIdApi).not.toHaveBeenCalled()
    expect(navigation.replace).not.toHaveBeenCalled()
    expect(wrapper.get('.analysis-task').text()).toContain('打开图表 #42')
  })

  it('C16: background generation shows its task ID before loading the matching diagram', async () => {
    let finish!: (task: unknown) => void
    diagramApi.submitDiagramAnalysisApi.mockResolvedValue(8)
    diagramApi.fetchDiagramByIdApi.mockResolvedValue({ ...original, id: '42', mermaidCode: 'flowchart TD\nA-->Generated' })
    projectApi.fetchTaskApi.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    const wrapper = workspace()
    await flushPromises()
    const generate = wrapper.findAll('button').find((button) => button.text() === '生成图表')!
    await generate.trigger('click')
    await flushPromises()
    expect(diagramApi.submitDiagramAnalysisApi).toHaveBeenCalledWith('1', expect.objectContaining({ selectedPaths: ['a.py'] }))
    expect(wrapper.get('.analysis-task').text()).toContain('任务 #8')
    expect(wrapper.get('.analysis-task').text()).toContain('任务中心')
    expect(generate.attributes('disabled')).toBeUndefined()
    expect(diagramApi.fetchDiagramByIdApi).not.toHaveBeenCalled()
    finish({ id: 8, project_id: 1, task_type: 'diagram', status: 'success', progress: 100, message: '图表生成成功', diagram_id: 42 })
    await flushPromises()
    expect(projectApi.fetchTaskApi).toHaveBeenCalledWith('8', expect.any(AbortSignal))
    expect(diagramApi.fetchDiagramByIdApi).toHaveBeenCalledWith(42)
    expect(useDiagramStore().currentDiagram?.id).toBe('42')
    expect(useTaskStore().currentTask?.taskId).toBe('8')
    expect(useTaskStore().currentTask?.status).toBe('success')
    expect(wrapper.get('.progress-card').text()).toContain('连接：disconnected')
    expect(wrapper.get('.progress-card').text()).toContain('执行完成')
  })

  it('replaces the old diagram ID after opening a new task result without a duplicate fetch', async () => {
    routeState.query = { diagramId: '41', from: 'tasks' }
    diagramApi.submitDiagramAnalysisApi.mockResolvedValue(20)
    diagramApi.fetchDiagramByIdApi.mockImplementation(async (id) => ({ ...original, id: String(id) }))
    projectApi.fetchTaskApi.mockResolvedValue({ id: 20, project_id: 1, task_type: 'diagram', status: 'success',
      progress: 100, diagram_id: 42 })
    const wrapper = workspace()
    await flushPromises()
    expect(useDiagramStore().currentDiagram?.id).toBe('41')
    await wrapper.findAll('button').find((button) => button.text() === '生成图表')!.trigger('click')
    await flushPromises()
    expect(useDiagramStore().currentDiagram?.id).toBe('42')
    expect(navigation.replace).toHaveBeenCalledWith({ query: { diagramId: '42', from: 'tasks' } })
    expect(diagramApi.fetchDiagramByIdApi.mock.calls).toEqual([[41], [42]])
  })

  it('blocks every export while browser navigation points to an unresolved diagram', async () => {
    const c = { ...original, id: '43' }
    routeState.query = { diagramId: c.id, version: '1' }
    diagramApi.fetchDiagramByIdApi.mockResolvedValueOnce(c).mockReturnValueOnce(new Promise(() => {}))
    const wrapper = workspace()
    await flushPromises()
    const exportButton = wrapper.findAll('button').find((button) => button.text() === '导出')!
    await exportButton.trigger('click')
    const dialog = wrapper.getComponent(ExportDialog)
    routeState.query = { diagramId: '42', version: '1' }
    await flushPromises()

    expect(diagramApi.fetchDiagramByIdApi).toHaveBeenLastCalledWith(42)
    expect(useDiagramStore().selectedHistoryKey).toBe('43:v1')
    expect(exportButton.attributes('disabled')).toBeDefined()
    expect(dialog.findAll('.export-grid button').every((button) => button.attributes('disabled') !== undefined)).toBe(true)
    dialog.vm.$emit('export', 'markdown')
    expect(downloadText).not.toHaveBeenCalled()
  })

  it('restores the displayed chart instead of the intermediate address after two back navigations', async () => {
    const c = { ...original, id: '43' }
    routeState.query = { diagramId: c.id, version: '1' }
    let complete!: (value: unknown) => void
    diagramApi.fetchDiagramByIdApi.mockResolvedValueOnce(c).mockReturnValueOnce(new Promise((resolve) => { complete = resolve }))
    // Bound the old implementation's alternating route writes in the regression.
    navigation.replace.mockImplementation(async ({ query }) => {
      if (navigation.replace.mock.calls.length <= 5) routeState.query = query
    })
    const wrapper = workspace()
    await flushPromises()
    routeState.query = { diagramId: '42', version: '1' }
    await flushPromises()
    const draft = c.mermaidCode + '\\n%% Draft C'
    await wrapper.get('.editor-card textarea').setValue(draft)
    routeState.query = { diagramId: '41', version: '1' }
    await flushPromises()

    expect(navigation.replace.mock.calls).toEqual([[{ query: { diagramId: '43', version: '1' } }]])
    const diagrams = useDiagramStore()
    expect(diagrams.loading).toBe(false)
    complete({ ...original, id: '42' })
    await flushPromises()
    expect(diagrams.editorContent).toBe(draft)
    expect(diagrams.selectedHistoryKey).toBe('43:v1')
    await wrapper.findAll('button').find((button) => button.text() === '导出')!.trigger('click')
    await wrapper.getComponent(ExportDialog).findAll('.export-grid button').find((button) => button.text() === 'MARKDOWN')!.trigger('click')
    expect(downloadText).toHaveBeenCalledWith(expect.stringContaining('%% Draft C'), 'Original_id43_from_v1_draft.md', 'text/markdown')
  })

  it('blocks export for an unresolved route version of the same diagram', async () => {
    const saved = { ...original, id: '43', version: 2 }
    routeState.query = { diagramId: '43', version: '2' }
    diagramApi.fetchDiagramByIdApi.mockResolvedValue(saved)
    diagramApi.fetchDiagramVersionApi.mockReturnValueOnce(new Promise(() => {}))
    const wrapper = workspace()
    await flushPromises()
    routeState.query = { diagramId: '43', version: '1' }
    await flushPromises()

    expect(diagramApi.fetchDiagramVersionApi).toHaveBeenCalledWith('1', '43', 1)
    expect(wrapper.findAll('button').find((button) => button.text() === '导出')!.attributes('disabled')).toBeDefined()
  })

  it('recovers a broken first task query using the original task ID', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const wrapper = workspace()
    try {
      diagramApi.submitDiagramAnalysisApi.mockResolvedValue(61)
      projectApi.fetchTaskApi.mockRejectedValueOnce(new Error('Network Error')).mockResolvedValueOnce({
        id: 61, project_id: 1, task_type: 'diagram', status: 'success', progress: 100, diagram_id: 42,
        result_json: { diagram_version: 1 },
      })
      diagramApi.fetchDiagramByIdApi.mockResolvedValue({ ...original, id: '42' })
      await flushPromises()
      await wrapper.findAll('button').find((button) => button.text() === '生成图表')!.trigger('click')
      await flushPromises()

      expect(wrapper.get('.progress-header').text()).toContain('查询恢复中')
      await vi.advanceTimersByTimeAsync(999)
      expect(projectApi.fetchTaskApi).toHaveBeenCalledTimes(1)
      await vi.advanceTimersByTimeAsync(1)
      await flushPromises()

      expect(projectApi.fetchTaskApi.mock.calls.map(([id]) => id)).toEqual(['61', '61'])
      expect(diagramApi.submitDiagramAnalysisApi).toHaveBeenCalledTimes(1)
      expect(wrapper.get('.analysis-task').text()).toContain('打开图表 #42')
      expect(wrapper.get('.progress-header').text()).toContain('100%')
      expect(wrapper.get('.timeline [data-task-id="61"]').text()).toContain('执行完成')
    } finally {
      vi.useRealTimers()
    }
  })

  it('keeps confirmed progress when polling stops and can resume the same task by hand', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const wrapper = workspace()
    try {
      diagramApi.submitDiagramAnalysisApi.mockResolvedValue(62)
      const task = { id: 62, project_id: 1, task_type: 'diagram', status: 'running', progress: 35 }
      projectApi.fetchTaskApi.mockReset()
        .mockResolvedValueOnce(task)
        .mockRejectedValue(new Error('Network Error'))
      await flushPromises()
      await wrapper.findAll('button').find((button) => button.text() === '生成图表')!.trigger('click')
      await flushPromises()
      expect(wrapper.get('.progress-header').text()).toContain('35%')

      for (const delay of [1000, 1000, 2000, 4000]) await vi.advanceTimersByTimeAsync(delay)
      expect(projectApi.fetchTaskApi).toHaveBeenCalledTimes(5)
      expect(wrapper.get('.progress-header').text()).toContain('查询中断')
      expect(wrapper.get('.progress-header').text()).toContain('35%')
      expect(wrapper.get('.timeline [data-task-id="62"]').text()).toContain('35%')
      await vi.advanceTimersByTimeAsync(5000)
      expect(projectApi.fetchTaskApi).toHaveBeenCalledTimes(5)

      projectApi.fetchTaskApi.mockResolvedValueOnce({ ...task, status: 'failed', stage: 'timeout', progress: 100, message: '任务超时' })
      await wrapper.findAll('button').find((button) => button.text() === '重查任务状态')!.trigger('click')
      await flushPromises()
      expect(projectApi.fetchTaskApi.mock.calls.map(([id]) => id)).toEqual(Array(6).fill('62'))
      expect(diagramApi.submitDiagramAnalysisApi).toHaveBeenCalledTimes(1)
      expect(wrapper.get('.progress-header').text()).toContain('执行失败')
      expect(wrapper.get('.analysis-task').text()).toContain('任务超时')
    } finally {
      vi.useRealTimers()
    }
  })

  it.each(['retry timer', 'in-flight request'])('cleans up a task query on workspace exit (%s)', async (stage) => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    const wrapper = workspace()
    try {
      diagramApi.submitDiagramAnalysisApi.mockResolvedValue(63)
      let resolve!: (value: unknown) => void
      projectApi.fetchTaskApi.mockReset().mockRejectedValueOnce(new Error('Network Error'))
        .mockReturnValueOnce(new Promise((done) => { resolve = done }))
      await flushPromises()
      await wrapper.findAll('button').find((button) => button.text() === '生成图表')!.trigger('click')
      await flushPromises()
      expect(wrapper.get('.progress-header').text()).toContain('查询恢复中')
      if (stage === 'in-flight request') await vi.advanceTimersByTimeAsync(1000)
      const signal = projectApi.fetchTaskApi.mock.lastCall?.[1] as AbortSignal
      wrapper.unmount()
      mounted.pop()
      if (stage === 'in-flight request') {
        expect(signal.aborted).toBe(true)
        resolve({ id: 63, project_id: 1, task_type: 'diagram', status: 'success', progress: 100, diagram_id: 42 })
      }
      await vi.advanceTimersByTimeAsync(10000)
      expect(projectApi.fetchTaskApi).toHaveBeenCalledTimes(stage === 'retry timer' ? 1 : 2)
      expect(diagramApi.fetchDiagramByIdApi).not.toHaveBeenCalled()
      expect(useTaskStore().currentTask).toBeNull()
    } finally {
      vi.useRealTimers()
    }
  })

  it('keeps an edited diagram and its route when the task completes', async () => {
    routeState.query = { diagramId: '41', from: 'tasks' }
    diagramApi.submitDiagramAnalysisApi.mockResolvedValue(21)
    diagramApi.fetchDiagramByIdApi.mockImplementation(async (id) => ({ ...original, id: String(id) }))
    let finish!: (value: unknown) => void
    projectApi.fetchTaskApi.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    const wrapper = workspace()
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '生成图表')!.trigger('click')
    await flushPromises()
    useDiagramStore().setEditorContent('flowchart TD\\nA-->Draft')
    finish({ id: 21, project_id: 1, task_type: 'diagram', status: 'success', progress: 100, diagram_id: 42 })
    await flushPromises()
    expect(useDiagramStore().currentDiagram?.id).toBe('41')
    expect(useDiagramStore().editorContent).toContain('Draft')
    expect(navigation.replace).not.toHaveBeenCalled()
    expect(routeState.query.diagramId).toBe('41')
  })

  it('keeps a manually opened diagram when an earlier task completes', async () => {
    routeState.query = { diagramId: '41', from: 'tasks' }
    diagramApi.submitDiagramAnalysisApi.mockResolvedValue(22)
    diagramApi.fetchDiagramByIdApi.mockImplementation(async (id) => ({ ...original, id: String(id) }))
    let finish!: (value: unknown) => void
    projectApi.fetchTaskApi.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    const wrapper = workspace()
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '生成图表')!.trigger('click')
    await flushPromises()
    routeState.query = { diagramId: '43', from: 'tasks' }
    await flushPromises()
    finish({ id: 22, project_id: 1, task_type: 'diagram', status: 'success', progress: 100, diagram_id: 42 })
    await flushPromises()
    expect(useDiagramStore().currentDiagram?.id).toBe('43')
    expect(routeState.query.diagramId).toBe('43')
    expect(navigation.replace).not.toHaveBeenCalled()
    expect(diagramApi.fetchDiagramByIdApi.mock.calls).toEqual([[41], [43]])
  })

  it('keeps the address and chart when the new result cannot be opened', async () => {
    routeState.query = { diagramId: '41', from: 'tasks' }
    diagramApi.submitDiagramAnalysisApi.mockResolvedValue(23)
    diagramApi.fetchDiagramByIdApi.mockImplementation(async (id) => {
      if (id === 42) throw new Error('读取图表失败')
      return { ...original, id: String(id) }
    })
    projectApi.fetchTaskApi.mockResolvedValue({ id: 23, project_id: 1, task_type: 'diagram', status: 'success',
      progress: 100, diagram_id: 42 })
    const wrapper = workspace()
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '生成图表')!.trigger('click')
    await flushPromises()
    expect(wrapper.get('.analysis-task').text()).toContain('读取图表失败')
    expect(useDiagramStore().currentDiagram?.id).toBe('41')
    expect(navigation.replace).not.toHaveBeenCalled()
  })

  it('never opens a completed diagram after its project is left', async () => {
    let finish!: (task: unknown) => void
    diagramApi.submitDiagramAnalysisApi.mockResolvedValue(12)
    projectApi.fetchTaskApi.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    projectApi.fetchProjectApi.mockImplementation(async (id) => ({ ...project, id, name: 'Project ' + id }))
    diagramApi.fetchDiagramApi.mockImplementation(async (id) => ({ ...original, id: 'd' + id, projectId: id }))
    const wrapper = workspace()
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '生成图表')!.trigger('click')
    await flushPromises()
    expect(wrapper.get('.analysis-task').text()).toContain('任务 #12')
    routeState.params.projectId = '2'
    await flushPromises()
    finish({ id: 12, project_id: 1, task_type: 'diagram', status: 'success', progress: 100, diagram_id: 88 })
    await flushPromises()
    expect(diagramApi.fetchDiagramByIdApi).not.toHaveBeenCalled()
    expect(useDiagramStore().currentDiagram?.projectId).toBe('2')
    expect(navigation.replace).not.toHaveBeenCalled()
    expect(wrapper.find('.analysis-task').exists()).toBe(false)
  })

  it('C19: a snapshot after reset cannot revive an old task', async () => {
    let finish!: (value: unknown) => void
    projectApi.fetchTaskApi.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    const tasks = useTaskStore()
    tasks.connect('1')
    const pending = tasks.loadTask('1', 7, 'sync')
    tasks.reset()
    tasks.connect('2')
    finish({ id: 7, project_id: 1, task_type: 'sync', status: 'success', progress: 100, message: 'A 项目同步完成', created_at: '' })
    await pending
    expect(tasks.currentTask).toBeNull()
    expect(tasks.taskHistory).toEqual([])
  })

  it('C18: save and redraw display edited provenance', async () => {
    const diagram = { ...original, id: '41' }
    const saved = { ...diagram, mermaidCode: 'flowchart TD\nA-->Edited', version: 2, generationMetadata: { generationMode: 'edited', qualityStatus: null, reason: '编辑后的图表' } }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce(diagram)
    diagramApi.saveDiagramApi.mockResolvedValue(saved)
    const wrapper = workspace()
    await flushPromises()
    useDiagramStore().setEditorContent(saved.mermaidCode)
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '保存')!.trigger('click')
    await flushPromises()
    expect(wrapper.get('.notice.info').text()).toContain('编辑后的图表')
    await wrapper.findAll('button').find((button) => button.text() === '重绘')!.trigger('click')
    await flushPromises()
    expect(useDiagramStore().currentDiagram?.generationMetadata?.generationMode).toBe('edited')
    expect(useDiagramStore().generationMetadata?.generationMode).toBe('edited')
    expect(wrapper.get('.notice.info').text()).toContain('编辑后的图表')
  })

  it('C17: parsing permits only one pending request', async () => {
    let finish!: (value: unknown) => void
    projectApi.parseProjectApi.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    const wrapper = mount(ProjectListView, { global: { stubs: { RouterLink: { template: '<a><slot /></a>' } } } })
    mounted.push(wrapper)
    await flushPromises()
    await wrapper.get('.project-checkbox input').trigger('change')
    const parse = wrapper.findAll('button').find((button) => button.text() === '解析')!
    await parse.trigger('click')
    await nextTick()
    expect(parse.attributes('disabled')).toBeDefined()
    for (const label of ['同步', '删除']) expect(wrapper.findAll('button').find((button) => button.text() === label)!.attributes('disabled')).toBeDefined()
    await parse.trigger('click')
    expect(projectApi.parseProjectApi).toHaveBeenCalledTimes(1)
    expect(projectApi.parseProjectApi).toHaveBeenCalledWith('1', 'async')
    finish({ task_id: 7, status: 'success', progress: 100 })
    await flushPromises()
    expect(parse.attributes('disabled')).toBeUndefined()
  })

  it.each(['success', 'failure', 'further edits'])('keeps a save through rejected browser back (%s)', async (outcome) => {
    const b = { ...original, id: '42', title: 'B' }
    const stored = { ...b, version: 2, mermaidCode: b.mermaidCode + '\n%% persisted' }
    routeState.query = { diagramId: '42', version: '1' }
    diagramApi.fetchDiagramByIdApi.mockResolvedValue(b)
    let finish!: (value: typeof stored) => void
    let fail!: (error: Error) => void
    diagramApi.saveDiagramApi.mockReturnValueOnce(new Promise((resolve, reject) => { finish = resolve; fail = reject }))
    const wrapper = workspace()
    await flushPromises()
    const editor = wrapper.get('.editor-card textarea')
    await editor.setValue(stored.mermaidCode)
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '保存')!.trigger('click')
    routeState.query = { diagramId: '41', version: '1' }
    await flushPromises()
    expect(routeState.query).toEqual({ diagramId: '42', version: '1' })
    const extra = stored.mermaidCode + '\n%% subsequent draft'
    if (outcome === 'further edits') await editor.setValue(extra)
    if (outcome === 'failure') fail(new Error('保存未成功'))
    else finish(stored)
    await flushPromises()
    expect(routeState.query).toEqual({ diagramId: '42', version: outcome === 'failure' ? '1' : '2' })
    expect(wrapper.get('[data-canvas]').text()).toBe(outcome === 'further edits' ? extra : stored.mermaidCode)
    expect(useDiagramStore().dirty).toBe(outcome !== 'success')
    expect(wrapper.findAll('button').find((button) => button.text() === '导出')!.attributes('disabled')).toBeUndefined()
    if (outcome === 'failure') expect(wrapper.text()).toContain('保存未成功')
  })

  it.each(['save first', 'history first', 'switched', 'failed save'])(
    'reconciles a save with a history request (%s)', async (outcome) => {
      const a = { ...original, id: '41', title: 'A', mermaidCode: 'flowchart TD\nA-->Old' }
      const b = { ...original, id: '42', title: 'B' }
      const saved = { ...b, version: 2, mermaidCode: b.mermaidCode + '\n%% persisted' }
      routeState.query = { diagramId: '42', version: '1' }
      diagramApi.fetchDiagramByIdApi.mockResolvedValue(b)
      workbenchApi.fetchDiagramVersionsApi.mockResolvedValue([b, a])
      let finishSave!: (value: typeof saved) => void
      let failSave!: (error: Error) => void
      let finishHistory!: (value: typeof a) => void
      let failHistory!: (error: Error) => void
      diagramApi.saveDiagramApi.mockReturnValueOnce(new Promise((resolve, reject) => { finishSave = resolve; failSave = reject }))
      diagramApi.fetchDiagramVersionApi.mockReturnValueOnce(new Promise((resolve, reject) => { finishHistory = resolve; failHistory = reject }))
      vi.spyOn(window, 'confirm').mockReturnValue(true)
      const wrapper = workspace()
      await flushPromises()
      await wrapper.get('.editor-card textarea').setValue(saved.mermaidCode)
      await flushPromises()
      await wrapper.findAll('button').find((button) => button.text() === '保存')!.trigger('click')
      await wrapper.get('[aria-label="图表版本"]').setValue('41:v1')
      if (outcome === 'save first') {
        finishSave(saved)
        await flushPromises()
      }
      if (outcome === 'switched') finishHistory(a)
      else failHistory(new Error('历史图读取失败'))
      await flushPromises()
      if (outcome === 'failed save') failSave(new Error('保存未成功'))
      else if (outcome !== 'save first') finishSave(saved)
      await flushPromises()
      const switched = outcome === 'switched'
      const failed = outcome === 'failed save'
      expect(routeState.query).toEqual({ diagramId: switched ? '41' : '42', version: switched || failed ? '1' : '2' })
      expect(wrapper.get('[data-canvas]').text()).toBe(switched ? a.mermaidCode : saved.mermaidCode)
      expect(wrapper.get('.editor-card textarea').attributes('readonly')).toBeUndefined()
      expect(useDiagramStore().dirty).toBe(failed)
      if (!failed) expect(useDiagramStore().historyList.some((item) => item.historyKey === '42:v2')).toBe(true)
    },
  )

  it('protects workspace drafts from route exit and permits clean exit', async () => {
    const wrapper = workspace()
    await flushPromises()
    const guard = navigation.leave.mock.lastCall?.[0]
    expect(typeof guard).toBe('function')
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    expect(guard()).toBe(true)
    expect(confirm).not.toHaveBeenCalled()
    const draft = original.mermaidCode + '\n%% keep me'
    await wrapper.get('.editor-card textarea').setValue(draft)
    expect(guard()).toBe(false)
    expect(wrapper.get('[data-canvas]').text()).toBe(draft)
    confirm.mockReturnValue(true)
    expect(guard()).toBe(true)
  })

  it.each(['latest', 'empty', 'failure', 'obsolete', 'draft'])('resolves browser back to the default chart (%s)', async (outcome) => {
    const a = { ...original, id: '41', title: 'A' }
    const b = { ...original, id: '42', title: 'B', mermaidCode: 'flowchart TD\nB-->Latest' }
    routeState.query = { diagramId: '41', version: '1' }
    diagramApi.fetchDiagramByIdApi.mockResolvedValue(a)
    let finish!: (value: typeof b | null) => void
    let fail!: (error: Error) => void
    diagramApi.fetchDiagramApi.mockImplementationOnce(() => new Promise((resolve, reject) => { finish = resolve; fail = reject }))
    const wrapper = workspace()
    await flushPromises()
    const exportButton = wrapper.findAll('button').find((button) => button.text() === '导出')!
    await exportButton.trigger('click')
    if (outcome === 'draft') await wrapper.get('.editor-card textarea').setValue(a.mermaidCode + '\n%% keep')
    routeState.query = {}
    await flushPromises()
    if (outcome === 'draft') {
      expect(routeState.query).toEqual({ diagramId: '41', version: '1' })
      expect(useDiagramStore().dirty).toBe(true)
      expect(diagramApi.fetchDiagramApi).not.toHaveBeenCalled()
    } else {
      expect(exportButton.attributes('disabled')).toBeDefined()
      expect(wrapper.findAll('button').find((button) => button.text() === 'MARKDOWN')!.attributes('disabled')).toBeDefined()
      if (outcome === 'obsolete') {
        routeState.query = { diagramId: '41', version: '1' }
        await flushPromises()
      }
      if (outcome === 'failure') fail(new Error('默认图读取失败'))
      else finish(outcome === 'empty' ? null : b)
      await flushPromises()
      expect(useDiagramStore().currentDiagram?.id).toBe(outcome === 'latest' ? '42' : outcome === 'empty' ? undefined : '41')
      expect(routeState.query).toEqual(['failure', 'obsolete'].includes(outcome) ? { diagramId: '41', version: '1' } : {})
      if (outcome === 'empty') expect(wrapper.text()).toContain('暂无图表')
      if (outcome === 'failure') expect(wrapper.text()).toContain('默认图读取失败')
    }
    diagramApi.fetchDiagramApi.mockResolvedValue(original)
  })

  it.each(['automatic', 'manual', 'leave'])('recovers project-list parsing without resubmitting (%s)', async (outcome) => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      const wrapper = mount(ProjectListView, { global: { stubs: { RouterLink: { template: '<a><slot /></a>' } } } })
      mounted.push(wrapper)
      const pendingProject = { ...project, status: 'unparsed', fileCount: 0 }
      projectApi.fetchProjectsApi.mockResolvedValue({ list: [pendingProject], pagination: { page: 1, pageSize: 10, total: 12 } })
      await flushPromises()
      await wrapper.get('input[placeholder="搜索项目名称"]').setValue('Project')
      await wrapper.findAll('button').find((button) => button.text() === '搜索')!.trigger('click')
      await flushPromises()
      useProjectStore().pagination.page = 2
      await wrapper.get('.project-checkbox input').trigger('change')
      const task = { id: 70, project_id: 1, task_type: 'parse', status: 'success', progress: 100, message: '解析完成' }
      projectApi.parseProjectApi.mockResolvedValueOnce({ task_id: 70, status: 'pending', progress: 0 })
      projectApi.fetchTaskApi.mockReset().mockRejectedValueOnce(new Error('Network Error'))
      if (outcome === 'automatic') projectApi.fetchTaskApi.mockResolvedValueOnce(task)
      else projectApi.fetchTaskApi.mockRejectedValue(new Error('Network Error'))
      await wrapper.findAll('button').find((button) => button.text() === '解析')!.trigger('click')
      await flushPromises()
      expect(wrapper.text()).toContain('查询恢复中')
      projectApi.fetchProjectsApi.mockResolvedValue({ list: [{ ...project, fileCount: 2 }], pagination: { page: 2, pageSize: 10, total: 12 } })
      if (outcome === 'leave') {
        wrapper.unmount()
        mounted.pop()
        await vi.advanceTimersByTimeAsync(10000)
        expect(projectApi.fetchTaskApi).toHaveBeenCalledTimes(1)
        return
      }
      for (const delay of outcome === 'automatic' ? [1000] : [1000, 2000, 4000]) await vi.advanceTimersByTimeAsync(delay)
      if (outcome === 'manual') {
        expect(wrapper.text()).toContain('查询中断')
        projectApi.fetchTaskApi.mockResolvedValueOnce(task)
        await wrapper.findAll('button').find((button) => button.text() === '重查任务状态')!.trigger('click')
      }
      await flushPromises()
      expect(projectApi.parseProjectApi).toHaveBeenCalledTimes(1)
      expect(projectApi.fetchTaskApi.mock.calls.map(([id]) => id)).toEqual(Array(outcome === 'automatic' ? 2 : 5).fill('70'))
      expect(projectApi.fetchProjectsApi).toHaveBeenLastCalledWith({ keyword: 'Project', page: 2, pageSize: 10 })
      expect(wrapper.text()).toContain('解析任务 #70 · 解析完成')
      expect(wrapper.get('.project-item').text()).toContain('已扫描文件：2')
    } finally {
      vi.useRealTimers()
    }
  })
  it('C21: creation has no unsupported description input', async () => {
    const wrapper = mount(ProjectListView, { global: { stubs: { RouterLink: { template: '<a><slot /></a>' } } } })
    mounted.push(wrapper)
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text().includes('新建项目'))!.trigger('click')
    expect(wrapper.text()).not.toContain('项目描述')
    expect(wrapper.text()).toContain('已扫描文件')
  })

  it.each(['failed POST', 'slow POST', 'accepted POST'])('transfers parse tracking only after an accepted submission (%s)', async (outcome) => {
    const a = { ...project, status: 'pending', fileCount: 0 }
    const b = { ...a, id: '2', name: 'Project 2' }
    const pagination = { page: 1, pageSize: 10, total: 2 }
    projectApi.fetchProjectsApi.mockResolvedValue({ list: [a, b], pagination })
    let finishA!: (value: unknown) => void
    projectApi.fetchTaskApi.mockReset().mockReturnValueOnce(new Promise((resolve) => { finishA = resolve }))
      .mockResolvedValue({ id: 82, project_id: 2, status: 'success', task_type: 'parse', message: 'B 已解析', progress: 100 })
    let acceptB!: (value: unknown) => void
    let rejectB!: (error: Error) => void
    projectApi.parseProjectApi.mockReset().mockResolvedValueOnce({ task_id: 81, status: 'pending', progress: 0 })
      .mockReturnValueOnce(new Promise((resolve, reject) => { acceptB = resolve; rejectB = reject }))
    const wrapper = projectList()
    await flushPromises()
    const boxes = wrapper.findAll('.project-checkbox input')
    const parse = wrapper.findAll('button').find((item) => item.text() === '解析')!
    await boxes[0].trigger('change')
    await parse.trigger('click')
    await flushPromises()
    const queryA = projectApi.fetchTaskApi.mock.calls[0][1] as AbortSignal
    await boxes[0].trigger('change')
    await boxes[1].trigger('change')
    await parse.trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-parse-task-id]').attributes('data-parse-task-id')).toBe('81')
    expect(queryA.aborted).toBe(false)
    projectApi.fetchProjectsApi.mockResolvedValue({ list: [{ ...a, status: 'ready', fileCount: 2 }, b], pagination })
    const aResult = { id: 81, project_id: 1, status: 'success', task_type: 'parse', message: 'A 已解析', progress: 100 }
    const bResult = { task_id: 82, status: 'pending', progress: 0 }
    if (outcome === 'accepted POST') {
      acceptB(bResult)
      await flushPromises()
      expect(queryA.aborted).toBe(true)
      finishA(aResult)
    } else {
      if (outcome === 'failed POST') rejectB(new Error('B 提交失败'))
      finishA(aResult)
      await flushPromises()
      expect(wrapper.get('[data-parse-task-id="81"]').text()).toContain('A 已解析')
      expect(wrapper.findAll('.project-item')[0].text()).toContain('已扫描文件：2')
      if (outcome === 'slow POST') acceptB(bResult)
    }
    await flushPromises()
    expect(projectApi.parseProjectApi.mock.calls).toEqual([['1', 'async'], ['2', 'async']])
    if (outcome === 'failed POST') {
      expect(wrapper.get('.notice.error').text()).toContain('B 提交失败')
      expect(wrapper.get('[data-parse-task-id="81"]').text()).toContain('A 已解析')
    } else {
      expect(wrapper.get('[data-parse-task-id="82"]').text()).toContain('B 已解析')
    }
  })

  it.each(['current', 'failed', 'other', 'partial stops', 'partial keeps'])(
    'stops parse monitoring only for projects actually deleted (%s)', async (outcome) => {
      vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
      try {
        const a = { ...project, status: 'pending', fileCount: 0 }
        const b = { ...a, id: '2', name: 'Project 2' }
        const both = outcome.startsWith('partial')
        const deletesA = outcome === 'current' || outcome === 'partial stops'
        const deletesB = outcome === 'other' || outcome === 'partial keeps'
        const remaining = [a, b].filter((row) => (row.id === '1' ? !deletesA : !deletesB))
        const pagination = { page: 1, pageSize: 10, total: 2 }
        projectApi.fetchProjectsApi.mockResolvedValue({ list: [a, b], pagination })
        projectApi.parseProjectApi.mockReset().mockResolvedValue({ task_id: 83, status: 'pending', progress: 0 })
        let finish!: (value: unknown) => void
        projectApi.fetchTaskApi.mockReset().mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
        projectApi.deleteProjectApi.mockReset().mockImplementation(async (id) => {
          if (id === '1' ? !deletesA : !deletesB) throw new Error('受控删除失败')
          return true
        })
        const wrapper = projectList()
        await flushPromises()
        const boxes = wrapper.findAll('.project-checkbox input')
        await boxes[0].trigger('change')
        await wrapper.findAll('button').find((item) => item.text() === '解析')!.trigger('click')
        await flushPromises()
        const query = projectApi.fetchTaskApi.mock.calls[0][1] as AbortSignal
        if (!both && outcome === 'other') await boxes[0].trigger('change')
        if (both || outcome === 'other') await boxes[1].trigger('change')
        projectApi.fetchProjectsApi.mockResolvedValue({ list: remaining, pagination: { ...pagination, total: remaining.length } })
        await wrapper.findAll('button').find((item) => item.text() === '删除')!.trigger('click')
        await flushPromises()
        expect(projectApi.deleteProjectApi.mock.calls.flat()).toEqual(both ? ['1', '2'] : [outcome === 'other' ? '2' : '1'])
        expect(query.aborted).toBe(deletesA)
        finish({ id: 83, project_id: 1, status: 'success', task_type: 'parse', message: 'A 已解析', progress: 100 })
        await flushPromises()
        await vi.advanceTimersByTimeAsync(10000)
        expect(projectApi.fetchTaskApi).toHaveBeenCalledTimes(1)
        if (deletesA) expect(wrapper.find('[data-parse-task-id="83"]').exists()).toBe(false)
        else expect(wrapper.get('[data-parse-task-id="83"]').text()).toContain('A 已解析')
        if (outcome === 'failed' || both) expect(wrapper.get('.notice.error').text()).toContain('受控删除失败')
        expect(wrapper.findAll('.project-item')).toHaveLength(remaining.length)
      } finally {
        vi.useRealTimers()
      }
    },
  )

  it('pins a save made on the default route and still follows the default on back', async () => {
    const a = { ...original, id: '41', title: 'Default A' }
    const b = { ...original, id: '42', title: 'New default B', mermaidCode: 'flowchart TD\nB-->Newest' }
    const saved = { ...a, version: 2, mermaidCode: a.mermaidCode + '\n%% default save marker' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce(a).mockResolvedValue(b)
    diagramApi.saveDiagramApi.mockResolvedValueOnce(saved)
    const wrapper = workspace()
    await flushPromises()
    const editor = wrapper.get('.editor-card textarea')
    await editor.setValue(saved.mermaidCode)
    await flushPromises()
    await wrapper.findAll('button').find((item) => item.text() === '保存')!.trigger('click')
    await flushPromises()
    expect(navigation.push).toHaveBeenCalledWith({ query: { diagramId: '41', version: '2' } })
    expect(wrapper.get('[data-canvas]').text()).toBe(saved.mermaidCode)
    routeState.query = {}
    await flushPromises()
    expect(wrapper.get('[data-canvas]').text()).toBe(b.mermaidCode)
  })

  it.each(['dirty', 'saving'])('only guards document unload while the workspace is %s', async (state) => {
    const a = { ...original, id: '41' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce(a)
    const wrapper = workspace()
    await flushPromises()
    const unload = () => window.dispatchEvent(new Event('beforeunload', { cancelable: true }))
    expect(unload()).toBe(true)
    const editor = wrapper.get('.editor-card textarea')
    if (state === 'dirty') {
      await editor.setValue(a.mermaidCode + '\n%% draft')
      expect(unload()).toBe(false)
      await editor.setValue(a.mermaidCode)
      expect(unload()).toBe(true)
      await editor.setValue(a.mermaidCode + '\n%% still dirty at unmount')
    } else {
      let finish!: (value: unknown) => void
      diagramApi.saveDiagramApi.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
      await wrapper.findAll('button').find((item) => item.text() === '保存')!.trigger('click')
      expect(useDiagramStore().dirty).toBe(false)
      expect(unload()).toBe(false)
      finish({ ...a, version: 2 })
      await flushPromises()
      expect(unload()).toBe(true)
    }
    wrapper.unmount()
    mounted.pop()
    expect(unload()).toBe(true)
  })

  it('C17: workspace sync permits only one pending request', async () => {
    let finish!: (value: unknown) => void
    projectApi.syncProjectApi.mockReturnValue(new Promise((resolve) => { finish = resolve }))
    projectApi.fetchTaskApi.mockResolvedValue({ id: 7, project_id: 1, task_type: 'sync', status: 'failed', progress: 100, message: 'ZIP 文件不存在', created_at: '' })
    const wrapper = workspace()
    await flushPromises()
    const sync = wrapper.findAll('button').find((button) => button.text() === '同步代码')!
    await sync.trigger('click')
    expect(sync.attributes('disabled')).toBeDefined()
    await sync.trigger('click')
    expect(projectApi.syncProjectApi).toHaveBeenCalledTimes(1)
    finish({ task_id: 7, status: 'failed', progress: 100 })
    await flushPromises()
    expect(sync.attributes('disabled')).toBeUndefined()
  })

  it('C16: an HTTP generation error loads the failed task snapshot', async () => {
    diagramApi.submitDiagramAnalysisApi.mockRejectedValue(Object.assign(new Error('服务器内部错误'), { taskId: 9 }))
    projectApi.fetchTaskApi.mockResolvedValue({ id: 9, project_id: 1, task_type: 'diagram', status: 'failed', progress: 100, message: '图表生成失败', created_at: '' })
    const wrapper = workspace()
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '生成图表')!.trigger('click')
    await flushPromises()
    expect(projectApi.fetchTaskApi).toHaveBeenCalledWith('9')
    expect(wrapper.get('.progress-card').text()).toContain('执行失败')
  })
})
