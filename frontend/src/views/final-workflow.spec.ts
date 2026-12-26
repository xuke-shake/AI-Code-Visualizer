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
const diagramApi = vi.hoisted(() => ({ fetchDiagramApi: vi.fn(), fetchDiagramByIdApi: vi.fn(), fetchDiagramVersionApi: vi.fn(), submitDiagramAnalysisApi: vi.fn(), generateDiagramApi: vi.fn(), saveDiagramApi: vi.fn(), shareDiagramApi: vi.fn(), removeDiagramApi: vi.fn(), previewDiagramMappingApi: vi.fn() }))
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
  props: { code: { type: String, default: '' }, loading: Boolean, renderRequestKey: { type: Number, default: 0 } }, emits: ['pending', 'rendered', 'object-click', 'flow-steps'],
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
    projectApi.fetchProjectApi.mockImplementation(async () => ({ ...project }))
    projectApi.fetchProjectTreeApi.mockResolvedValue([{ id: 'f1', type: 'file', name: 'a.py', path: 'a.py' }])
    diagramApi.fetchDiagramApi.mockResolvedValue(original)
    diagramApi.submitDiagramAnalysisApi.mockReset()
    diagramApi.previewDiagramMappingApi.mockReset()
    diagramApi.removeDiagramApi.mockReset()
    workbenchApi.fetchFunctionsApi.mockReset().mockResolvedValue([])
    workbenchApi.fetchDiagramVersionsApi.mockReset().mockResolvedValue([])
    qaApi.fetchQuestionHistoryApi.mockReset().mockResolvedValue([])
    qaApi.askProjectApi.mockReset()
    useUserStore().hydrate = vi.fn().mockResolvedValue(true)
  })
  afterEach(() => { mounted.splice(0).forEach((wrapper) => wrapper.unmount()); vi.restoreAllMocks() })


  const syncResult = { task_id: 700, status: 'success', progress: 100 }
  const syncTask = { ...syncResult, id: 700, project_id: 1, task_type: 'sync', message: '同步成功' }
  const action = (w: ReturnType<typeof workspace>, label: string) => w.findAll('button').find((b) => b.text() === label)!
  async function startSync(w: ReturnType<typeof workspace>) {
    projectApi.syncProjectApi.mockResolvedValueOnce(syncResult)
    projectApi.fetchTaskApi.mockResolvedValueOnce(syncTask)
    await action(w, '同步代码').trigger('click')
    await flushPromises()
  }

  it.each(['before', 'during'])('preserves explicit empty file selection %s refresh', async (timing) => {
    const w = workspace()
    await flushPromises()
    let finish!: () => void
    const wait = new Promise<void>((resolve) => { finish = resolve })
    projectApi.fetchProjectsApi.mockImplementationOnce(async () => {
      await wait
      return { list: [project], pagination: { page: 1, pageSize: 10, total: 1 } }
    })
    if (timing === 'before') await action(w, '清空').trigger('click')
    await startSync(w)
    if (timing === 'during') await action(w, '清空').trigger('click')
    finish()
    await flushPromises()
    expect(w.find('.chat-header p').text()).toContain('已选 0 个文件')
  })

  it('holds submissions until the refreshed tree is installed', async () => {
    const w = workspace()
    await flushPromises()
    let finish!: (items: unknown[]) => void
    projectApi.fetchProjectTreeApi.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    await startSync(w)
    expect(action(w, '生成图表').attributes('disabled')).toBeDefined()
    await action(w, '生成图表').trigger('click')
    finish([{ id: 'f2', type: 'file', path: 'b.ts', name: 'b.ts' }])
    await flushPromises()
    expect(diagramApi.submitDiagramAnalysisApi).not.toHaveBeenCalled()
    expect(w.find('.chat-header p').text()).toContain('已选 0 个文件')
  })

  it.each(['list', 'tree'])('recovers from a failed %s refresh without resubmitting sync', async (step) => {
    const w = workspace()
    await flushPromises()
    const request = step === 'list' ? projectApi.fetchProjectsApi : projectApi.fetchProjectTreeApi
    request.mockRejectedValueOnce(new Error('offline'))
    await startSync(w)
    expect(action(w, '生成图表').attributes('disabled')).toBeDefined()
    await action(w, '重试刷新').trigger('click')
    await flushPromises()
    expect(w.text()).not.toContain('刷新失败')
    expect(action(w, '生成图表').attributes('disabled')).toBeUndefined()
    expect(projectApi.syncProjectApi).toHaveBeenCalledTimes(1)
  })

  it('keeps the newer sync failure visible when diagram polling finishes late', async () => {
    const w = workspace()
    await flushPromises()
    let finish!: (data: unknown) => void
    diagramApi.submitDiagramAnalysisApi.mockResolvedValueOnce(699)
    projectApi.fetchTaskApi.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    await action(w, '生成图表').trigger('click')
    await flushPromises()
    projectApi.syncProjectApi.mockResolvedValueOnce({ ...syncResult, status: 'failed' })
    projectApi.fetchTaskApi.mockResolvedValueOnce({ ...syncTask, status: 'failed', message: '同步失败' })
    await action(w, '同步代码').trigger('click')
    await flushPromises()
    finish({ id: 699, project_id: 1, task_type: 'diagram', status: 'failed', progress: 70, message: '模型超时' })
    await flushPromises()
    expect(useTaskStore().currentTask?.taskId).toBe('700')
    expect(useTaskStore().taskHistory.find((t) => t.taskId === '699')?.message).toBe('模型超时')
  })

  it('does not carry the previous project sync lock to another project', async () => {
    const w = workspace()
    await flushPromises()
    let finish!: (data: unknown) => void
    projectApi.syncProjectApi.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    await action(w, '同步代码').trigger('click')
    projectApi.fetchProjectApi.mockResolvedValueOnce({ ...project, id: '2', name: 'Project 2' })
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...original, id: '52', projectId: '2' })
    routeState.params.projectId = '2'
    await flushPromises()
    expect(action(w, '同步代码').attributes('disabled')).toBeUndefined()
    finish(syncResult)
    await flushPromises()
    expect(useTaskStore().currentTask).toBeNull()
  })

  it('keeps a deleted diagram draft for export without saving to the removed id', async () => {
    const d1 = { ...original, id: '41' }, d2 = { ...original, id: '42' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...d1, versions: [d1, d2] })
    workbenchApi.fetchDiagramVersionsApi.mockRejectedValueOnce(new Error('offline'))
    const w = workspace()
    await flushPromises()
    await w.get('.editor-card textarea').setValue('flowchart TD\nChanged-->B')
    workbenchApi.fetchDiagramVersionsApi.mockResolvedValueOnce([d2])
    await w.get('[aria-label="重试加载历史图表"]').trigger('click')
    await flushPromises()
    expect(w.text()).toContain('原图已被删除')
    expect(action(w, '保存').attributes('disabled')).toBeDefined()
    expect(diagramApi.saveDiagramApi).not.toHaveBeenCalled()
    await action(w, '导出').trigger('click')
    await w.getComponent(ExportDialog).findAll('button').find((b) => b.text() === 'MARKDOWN')!.trigger('click')
    expect(vi.mocked(downloadText).mock.calls[0][0]).toContain('Changed-->B')
  })

  it('keeps generation available when a pinned chart was removed during sync', async () => {
    routeState.query = { diagramId: '41', version: '1' }
    const old = { ...original, id: '41' }, latest = { ...original, id: '42' }
    diagramApi.fetchDiagramByIdApi.mockResolvedValueOnce(old)
    const w = workspace()
    await flushPromises()
    expect(useDiagramStore().currentDiagram?.id).toBe('41')
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...latest, versions: [latest] })
    diagramApi.fetchDiagramVersionApi.mockRejectedValueOnce(new Error('历史图已删除'))
    workbenchApi.fetchDiagramVersionsApi.mockResolvedValueOnce([latest])
    await startSync(w)
    expect(w.text()).not.toContain('同步后工作台刷新失败')
    expect(w.text()).toContain('原图已被删除')
    expect(action(w, '生成图表').attributes('disabled')).toBeUndefined()
  })

  it('does not open a stale generation after a subsequent sync', async () => {
    const latest = { ...original, id: '42' }
    diagramApi.fetchDiagramApi.mockResolvedValue(latest)
    const w = workspace()
    await flushPromises()
    let finish!: (data: unknown) => void
    diagramApi.submitDiagramAnalysisApi.mockResolvedValueOnce(699)
    projectApi.fetchTaskApi.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    await action(w, '生成图表').trigger('click')
    await flushPromises()
    await startSync(w)
    finish({ id: 699, project_id: 1, task_type: 'diagram', status: 'success', progress: 100,
      diagram_id: 41, result_json: { diagram_version: 1, code_version: 'old' } })
    await flushPromises()
    expect(useTaskStore().currentTask?.taskId).toBe('700')
    expect(useDiagramStore().currentDiagram?.id).toBe('42')
    expect(diagramApi.fetchDiagramByIdApi).not.toHaveBeenCalled()
    expect(w.text()).toContain('打开图表 #41')
  })

  it('disables another sync until project details are usable', async () => {
    const w = workspace()
    await flushPromises()
    let finish!: (data: unknown) => void
    projectApi.fetchProjectApi.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    await startSync(w)
    expect(action(w, '同步代码').attributes('disabled')).toBeDefined()
    await action(w, '同步代码').trigger('click')
    finish({ ...project })
    await flushPromises()
    expect(action(w, '同步代码').attributes('disabled')).toBeUndefined()
    expect(w.text()).not.toContain('正在同步代码')
    expect(projectApi.syncProjectApi).toHaveBeenCalledTimes(1)
  })

  it('recognizes deletion in the latest diagram catalog and preserves the draft', async () => {
    const d1 = { ...original, id: '41' }, d2 = { ...original, id: '42' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...d1, versions: [d1, d2] })
    const w = workspace()
    await flushPromises()
    const s = useDiagramStore()
    await w.get('.editor-card textarea').setValue('flowchart TD\nC-->D')
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...d2, versions: [d2] })
    await startSync(w)
    expect(s.currentRemoved).toBe(true)
    workbenchApi.fetchDiagramVersionsApi.mockResolvedValueOnce([d2])
    await s.loadHistoryCatalog('1')
    expect(s.currentRemoved).toBe(true)
    expect(s.editorContent).toContain('C-->D')
    expect(action(w, '保存').attributes('disabled')).toBeDefined()
    await action(w, '保存').trigger('click')
    expect(diagramApi.saveDiagramApi).not.toHaveBeenCalled()
  })

  it('ignores an older task catalog when sync has confirmed deletion', async () => {
    const d1 = { ...original, id: '41' }, d2 = { ...original, id: '42' }
    workbenchApi.fetchDiagramVersionsApi.mockResolvedValueOnce([d1])
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...d1, versions: [d1] })
    const w = workspace()
    await flushPromises()
    let finishTask!: (data: unknown) => void
    diagramApi.submitDiagramAnalysisApi.mockResolvedValueOnce(699)
    projectApi.fetchTaskApi.mockReturnValueOnce(new Promise((resolve) => { finishTask = resolve }))
    await action(w, '生成图表').trigger('click')
    await flushPromises()
    await w.get('.editor-card textarea').setValue('flowchart TD\nC-->D')
    let finishCatalog!: (data: unknown) => void
    workbenchApi.fetchDiagramVersionsApi.mockReturnValueOnce(new Promise((resolve) => { finishCatalog = resolve }))
    finishTask({ id: 699, project_id: 1, task_type: 'diagram', status: 'success', progress: 100,
      diagram_id: 42, result_json: { diagram_version: 1 } })
    await flushPromises()
    expect(workbenchApi.fetchDiagramVersionsApi).toHaveBeenCalledTimes(2)
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...d2, versions: [d2] })
    await startSync(w)
    const store = useDiagramStore()
    expect(store.currentRemoved).toBe(true)
    finishCatalog([d2, d1])
    await flushPromises()
    expect(store.currentRemoved).toBe(true)
    expect(store.historyList.map((item) => item.id)).toEqual(['42'])
    expect(store.dirty).toBe(true)
    expect(store.catalogLoading).toBe(false)
    expect(action(w, '保存').attributes('disabled')).toBeDefined()
    await action(w, '保存').trigger('click')
    expect(diagramApi.saveDiagramApi).not.toHaveBeenCalled()
  })

  it('exports inferred source conditions and supporting nodes', async () => {
    const source = { nodeId: 'A', filePath: 'test.py', startLine: 10, endLine: 10, referenceLine: 10,
      referenceKind: 'retained_default', guardLine: 20, evidenceNodes: ['D', 'Y'], alsoCited: true, codeVersion: 'rev', code: 'result = default' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...original, id: '42', codeVersion: 'rev', sourceMap: { A: source } })
    const w = workspace()
    await flushPromises()
    await action(w, '导出').trigger('click')
    await w.getComponent(ExportDialog).findAll('button').find((b) => b.text() === 'MARKDOWN')!.trigger('click')
    const md = vi.mocked(downloadText).mock.calls[0][0]
    expect(md).toContain('"guard_line":20')
    expect(md).toContain('"also_cited":true')
    expect(md).toContain('"evidence_nodes":["D","Y"]')
  })

  it('reopens the closed source panel for a clicked diagram object', async () => {
    const source = { filePath: 'a.py', startLine: 3, endLine: 3, code: 'return 42' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...original, id: '41', sourceMap: { A: source } })
    const wrapper = workspace()
    await flushPromises()
    await wrapper.get('.source-panel-wrapper .panel-toggle').trigger('click')
    expect(wrapper.find('.source-panel').exists()).toBe(false)
    wrapper.getComponent(CanvasStub).vm.$emit('object-click', { label: 'Answer', nodeId: 'A', candidates: ['A'] })
    await nextTick()
    expect(wrapper.get('.source-panel').text()).toContain('a.py')
    expect(wrapper.get('.source-panel').text()).toContain(source.code)
  })

  it('opens the cited Vue line by id for Chinese business nodes with identical labels', async () => {
    const source = {
      nodeId: 'A', objectLabel: '创建项目', filePath: 'src/Project.vue', codeVersion: 'v1',
      startLine: 8, endLine: 9, referenceLine: 9, code: 'const data = form.value\nawait createProject(data)',
    }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({
      ...original, mermaidCode: 'flowchart TD\nA["创建项目"] --> B["创建项目"]', sourceMap: { A: source },
    })
    const wrapper = workspace()
    await flushPromises()
    const canvas = wrapper.getComponent(CanvasStub)
    canvas.vm.$emit('flow-steps', [{ id: 'A', label: '创建项目' }], canvas.props('code'), canvas.props('renderRequestKey'))
    await nextTick()
    expect(wrapper.get('.step-chip').text()).toContain('src/Project.vue:9')
    canvas.vm.$emit('object-click', { label: '创建项目', nodeId: 'A', candidates: ['A'] })
    await nextTick()
    expect(wrapper.get('.source-meta').text()).toContain('src/Project.vue')
    expect(wrapper.get('.model-reference code').text()).toBe('await createProject(data)')
    canvas.vm.$emit('object-click', { label: '创建项目', nodeId: 'B', candidates: ['B'] })
    await nextTick()
    expect(wrapper.find('.model-reference').exists()).toBe(false)
    expect(wrapper.get('.source-panel').text()).not.toContain('createProject(data)')
  })

  it('switches node locations, resets on a new selection, and exports each range once', async () => {
    const primary = {
      nodeId: 'A', objectLabel: '保存项目', filePath: 'src/Form.vue', fileHash: 'form', codeVersion: 'v1',
      startLine: 2, endLine: 2, referenceLine: 2, code: 'save()', locationLabel: '提交表单',
    }
    const second = {
      ...primary, filePath: 'api/save.ts', fileHash: 'api', locationLabel: '请求保存',
      startLine: 7, endLine: 8, referenceLine: 8, code: 'validate()\npost()', referenceKind: 'reviewed',
    }
    const fallback = {
      ...primary, nodeId: 'B', objectLabel: '采用默认值', filePath: 'app.py', fileHash: 'py', code: 'result = base',
      referenceKind: 'retained_default', guardLine: 5,
      callSites: { A: [{ status: 'resolved', caller: 'submit', version: 'form', source: 'save()', evidence: 'save()',
        start_line: 2, end_line: 2, start_col: 0, end_col: 6 }] },
    }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({
      ...original, id: '41', codeVersion: 'v1', mermaidCode: 'flowchart TD\nA[保存项目] --> B[采用默认值]',
      sourceMap: { A: { ...primary, sourceLocations: [primary, second] }, B: fallback },
    })
    const wrapper = workspace()
    await flushPromises()
    const select = async (item: typeof primary) => {
      wrapper.getComponent(CanvasStub).vm.$emit('object-click', { label: item.objectLabel, candidates: [item.nodeId] })
      await nextTick()
    }
    await select(primary)
    const buttons = () => wrapper.findAll('[aria-label="选择源码位置"] button')
    expect(buttons().map((b) => b.attributes('aria-pressed'))).toEqual(['true', 'false'])
    expect(buttons()[1].text()).toContain('请求保存')
    expect(buttons()[1].text()).toContain('save.ts:8')
    await buttons()[1].trigger('click')
    expect(buttons()[1].attributes('aria-pressed')).toBe('true')
    expect(wrapper.get('.source-meta').text()).toContain('已复核第 8 行')
    expect(wrapper.get('.model-reference code').text()).toBe('post()')
    await select(fallback)
    expect(buttons()).toHaveLength(0)
    expect(wrapper.get('.source-meta').text()).toContain('沿用第 2 行的默认值')
    await select(primary)
    expect(wrapper.get('.model-reference code').text()).toBe('save()')
    await buttons()[1].trigger('click')
    await wrapper.findAll('button').find((button) => button.text() === '导出')!.trigger('click')
    await wrapper.getComponent(ExportDialog).findAll('.export-grid button').find((button) => button.text() === 'MARKDOWN')!.trigger('click')
    const proof = JSON.parse(vi.mocked(downloadText).mock.calls[0][0].split('```json\n')[1].split('\n')[0])
    expect(proof.locations).toEqual([['A', 'src/Form.vue', 2, 2], ['A', 'api/save.ts', 7, 8], ['B', 'app.py', 2, 2]])
    expect(proof.calls).toHaveLength(1)
    useDiagramStore().currentDiagram!.version++
    await nextTick()
    expect(wrapper.get('.model-reference code').text()).toBe('save()')
  })

  it('keeps an in-progress draft editable and exportable when a newer version appears', async () => {
    const base = { ...original, id: '41' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...base, versions: [base] })
    workbenchApi.fetchDiagramVersionsApi.mockRejectedValueOnce(new Error('offline'))
    const wrapper = workspace()
    await flushPromises()
    const editor = wrapper.get('.editor-card textarea')
    await editor.setValue('flowchart TD\nChanged-->B')
    workbenchApi.fetchDiagramVersionsApi.mockResolvedValueOnce([{ ...base, version: 2 }, base])
    await wrapper.get('[aria-label="重试加载历史图表"]').trigger('click')
    await flushPromises()
    expect(editor.attributes('readonly')).toBeUndefined()
    expect(wrapper.get('.editor-card .btn-primary').attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('请先导出草稿')
    const draft = 'flowchart TD\nChanged-->C'
    await editor.setValue(draft)
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '导出')!.trigger('click')
    const dialog = wrapper.getComponent(ExportDialog)
    expect(dialog.text()).toContain('未保存草稿')
    await dialog.findAll('.export-grid button').find((button) => button.text() === 'MARKDOWN')!.trigger('click')
    const [markdown, name] = vi.mocked(downloadText).mock.calls[0]
    expect(markdown).toContain(draft)
    expect(markdown).toContain('"draft":true')
    expect(name).toContain('_from_v1_draft.md')
    expect(diagramApi.saveDiagramApi).not.toHaveBeenCalled()
    await editor.setValue(base.mermaidCode)
    expect(editor.attributes('readonly')).toBeDefined()
  })

  it('keeps a rename open and pins its version across background catalog updates', async () => {
    const base = { ...original, id: '41' }
    const newer = { ...base, title: 'Remote', version: 2 }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...base, versions: [base] })
    const wrapper = workspace()
    await flushPromises()
    await wrapper.get('[aria-label="改名图表 #41"]').trigger('click')
    workbenchApi.fetchDiagramVersionsApi.mockResolvedValueOnce([base]).mockResolvedValue([newer, base])
    const store = useDiagramStore()
    await store.loadHistoryCatalog('1')
    await nextTick()
    const input = 'input[aria-label="图表标题"]'
    await wrapper.get(input).setValue('Local')
    await store.loadHistoryCatalog('1')
    await nextTick()
    diagramApi.saveDiagramApi.mockRejectedValueOnce(Object.assign(new Error('版本冲突'), { status: 409 }))
    await wrapper.get(input).trigger('keydown.enter')
    await flushPromises()
    expect(diagramApi.saveDiagramApi).toHaveBeenCalledWith('1', '41', { title: 'Local', version: 1 })
    expect(wrapper.text()).toContain('版本冲突')
    expect((wrapper.get(input).element as HTMLInputElement).value).toBe('Local')
    diagramApi.saveDiagramApi.mockResolvedValueOnce({ ...newer, title: 'Local', version: 3 })
    await wrapper.get(input).trigger('keydown.enter')
    await flushPromises()
    expect(diagramApi.saveDiagramApi).toHaveBeenLastCalledWith('1', '41', { title: 'Local', version: 2 })
  })

  it('distinguishes multiple reference lines sharing the same context in Markdown', async () => {
    const first = {
      nodeId: 'A', filePath: 'x.py', startLine: 336, endLine: 339, codeVersion: 'r1', code: 'a\nb\nc\nd',
      referenceLine: 337, locationLabel: '采用结果',
    }
    const second = { ...first, referenceLine: 338, locationLabel: '标记生成方式', referenceKind: 'reviewed' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({
      ...original, id: '41', codeVersion: 'r1',
      sourceMap: { A: { ...first, sourceLocations: [first, second] }, B: {
        nodeId: 'B', codeVersion: 'r1', filePath: 'b.py', startLine: 2, endLine: 2, code: 'done()',
      } },
    })
    const wrapper = workspace()
    await flushPromises()
    await wrapper.findAll('button').find((button) => button.text() === '导出')!.trigger('click')
    const dialog = wrapper.getComponent(ExportDialog)
    await dialog.findAll('.export-grid button').find((button) => button.text() === 'MARKDOWN')!.trigger('click')
    const proof = JSON.parse(vi.mocked(downloadText).mock.calls[0][0].split('```json\n')[1].split('\n')[0])
    const range = { node_id: 'A', file_path: 'x.py', start_line: 336, end_line: 339 }
    expect(proof.locations).toEqual([['A', 'x.py', 336, 339], ['A', 'x.py', 336, 339], ['B', 'b.py', 2, 2]])
    expect(proof.location_details).toEqual([
      { ...range, reference_line: 337, location_label: '采用结果', reference_kind: 'model' },
      { ...range, reference_line: 338, location_label: '标记生成方式', reference_kind: 'reviewed' },
      { node_id: 'B', file_path: 'b.py', start_line: 2, end_line: 2,
        reference_line: null, location_label: null, reference_kind: null },
    ])
  })

  it('retries a failed history catalog without replacing the canvas and shows diagram types', async () => {
    const current = { ...original, id: '41' }
    const other = { id: '40', version: 1, type: 'sequenceDiagram', title: 'Earlier', savedAt: '' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce(current)
    let fail!: (error: Error) => void
    workbenchApi.fetchDiagramVersionsApi.mockReturnValueOnce(new Promise((_, reject) => { fail = reject }))
      .mockResolvedValueOnce([current, other])
    const wrapper = workspace()
    await flushPromises()
    fail(new Error('目录暂不可用'))
    await flushPromises()
    const retry = '[aria-label="重试加载历史图表"]'
    expect(wrapper.get('[data-canvas]').text()).toBe(current.mermaidCode)
    await wrapper.get(retry).trigger('click')
    await flushPromises()
    expect(workbenchApi.fetchDiagramVersionsApi).toHaveBeenCalledTimes(2)
    expect(wrapper.find(retry).exists()).toBe(false)
    expect(wrapper.get('option[value="41:v1"]').text()).toContain('流程图')
    expect(wrapper.get('option[value="40:v1"]').text()).toContain('时序图')
    expect(useDiagramStore().selectedHistoryKey).toBe('41:v1')
    expect(wrapper.get('[data-canvas]').text()).toBe(current.mermaidCode)
    expect(diagramApi.fetchDiagramApi).toHaveBeenCalledTimes(1)
  })

  it.each(['success', 'conflict'])('renames the current diagram without changing its code or overwriting its history (%s)', async (outcome) => {
    const current = { ...original, id: '41' }
    const saved = { ...current, title: 'Payment', version: 2 }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce(current)
    if (outcome === 'conflict') diagramApi.saveDiagramApi.mockRejectedValueOnce(new Error('图表已有更新版本'))
    else diagramApi.saveDiagramApi.mockResolvedValueOnce(saved)
    const wrapper = workspace()
    await flushPromises()
    await wrapper.get('[aria-label="改名图表 #41"]').trigger('click')
    const title = wrapper.get('input[aria-label="图表标题"]')
    await title.setValue('   ')
    await title.trigger('keydown.enter')
    expect(diagramApi.saveDiagramApi).not.toHaveBeenCalled()
    await title.setValue(saved.title)
    await wrapper.findAll('button').find((button) => button.text() === '保存改名')!.trigger('click')
    await flushPromises()
    expect(diagramApi.saveDiagramApi).toHaveBeenCalledTimes(1)
    expect(diagramApi.saveDiagramApi).toHaveBeenCalledWith('1', '41', { title: saved.title, version: 1 })
    expect(wrapper.get('[data-canvas]').text()).toBe(current.mermaidCode)
    expect(wrapper.get('option[value="41:v1"]').text()).toContain(current.title)
    if (outcome === 'conflict') {
      expect(wrapper.text()).toContain('图表已有更新版本')
      expect(useDiagramStore().selectedHistoryKey).toBe('41:v1')
      expect(wrapper.find('option[value="41:v2"]').exists()).toBe(false)
    } else {
      expect(wrapper.get('option[value="41:v2"]').text()).toContain(saved.title)
      expect(useDiagramStore().selectedHistoryKey).toBe('41:v2')
      expect(routeState.query).toEqual({ diagramId: '41', version: '2' })
    }
  })

  it('disables renaming while a diagram has unsaved edits', async () => {
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...original, id: '41' })
    const wrapper = workspace()
    await flushPromises()
    const rename = wrapper.get('[aria-label="改名图表 #41"]')
    const editor = wrapper.get('.editor-card textarea')
    await editor.setValue(original.mermaidCode + '\nB-->C')
    expect(rename.attributes('disabled')).toBeDefined()
    expect(diagramApi.saveDiagramApi).not.toHaveBeenCalled()
    await editor.setValue(original.mermaidCode)
    expect(rename.attributes('disabled')).toBeUndefined()
  })

  it('keeps the title draft but uses the new version after saving code with rename collapsed', async () => {
    const current = { ...original, id: '41' }
    const edited = { ...current, version: 2, mermaidCode: 'flowchart TD\nA-->C' }
    const renamed = { ...edited, version: 3, title: 'Orders' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce(current)
    diagramApi.saveDiagramApi.mockResolvedValueOnce(edited).mockResolvedValueOnce(renamed)
    const wrapper = workspace()
    await flushPromises()
    const toggle = wrapper.get('.manage-diagrams summary')
    await toggle.trigger('click')
    await wrapper.get('[aria-label="改名图表 #41"]').trigger('click')
    await wrapper.get('input[aria-label="图表标题"]').setValue(renamed.title)
    await toggle.trigger('click')
    await wrapper.get('.editor-card textarea').setValue(edited.mermaidCode)
    await flushPromises()
    await wrapper.get('.editor-card .btn-primary').trigger('click')
    await flushPromises()
    expect(useDiagramStore().selectedHistoryKey).toBe('41:v2')
    await toggle.trigger('click')
    await wrapper.get('.manage-diagrams .btn-primary').trigger('click')
    await flushPromises()
    expect(diagramApi.saveDiagramApi).toHaveBeenLastCalledWith('1', '41', { title: renamed.title, version: 2 })
    expect(useDiagramStore().selectedHistoryKey).toBe('41:v3')
    expect(wrapper.get('[data-canvas]').text()).toBe(edited.mermaidCode)
  })

  it('closes a completed rename after switching diagrams while saving', async () => {
    const current = { ...original, id: '41' }
    const other = { ...original, id: '40', title: 'Earlier', mermaidCode: 'flowchart TD\nX-->Y' }
    let finish!: (value: unknown) => void
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...current, versions: [current, other] })
    diagramApi.saveDiagramApi.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    diagramApi.fetchDiagramVersionApi.mockResolvedValueOnce(other)
    const wrapper = workspace()
    await flushPromises()
    await wrapper.get('[aria-label="改名图表 #41"]').trigger('click')
    const input = 'input[aria-label="图表标题"]'
    await wrapper.get(input).setValue('Orders')
    await wrapper.get(input).trigger('keydown.enter')
    await wrapper.get('[aria-label="图表版本"]').setValue('40:v1')
    await flushPromises()
    finish({ ...current, title: 'Orders', version: 2 })
    await flushPromises()
    expect(wrapper.find(input).exists()).toBe(false)
    expect(wrapper.get('option[value="41:v2"]').text()).toContain('Orders')
    expect(useDiagramStore().selectedHistoryKey).toBe('40:v1')
    expect(wrapper.get('[data-canvas]').text()).toBe(other.mermaidCode)
  })

  it.each(['conflict', 'network', 'leave'])('handles a late rename failure after switching (%s)', async (mode) => {
    const current = { ...original, id: '41' }
    const other = { ...original, id: '40', title: 'Earlier', mermaidCode: 'flowchart TD\nX-->Y' }
    const newer = { ...current, version: 2, title: 'Remote' }
    let reject!: (error: Error) => void
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...current, versions: [current, other] })
    diagramApi.saveDiagramApi.mockReturnValueOnce(new Promise((_, fail) => { reject = fail }))
    const wrapper = workspace()
    await flushPromises()
    const input = 'input[aria-label="图表标题"]'
    await wrapper.get('[aria-label="改名图表 #41"]').trigger('click')
    await wrapper.get(input).setValue('Orders')
    await wrapper.get(input).trigger('keydown.enter')
    if (mode === 'leave') {
      projectApi.fetchProjectApi.mockResolvedValueOnce({ ...project, id: '2' })
      diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...other, projectId: '2' })
      routeState.params.projectId = '2'
    } else {
      diagramApi.fetchDiagramVersionApi.mockResolvedValueOnce(other)
      await wrapper.get('[aria-label="图表版本"]').setValue('40:v1')
    }
    await flushPromises()
    const calls = workbenchApi.fetchDiagramVersionsApi.mock.calls.length
    let refresh!: (versions: unknown) => void
    if (mode === 'conflict') {
      workbenchApi.fetchDiagramVersionsApi.mockReturnValueOnce(new Promise((resolve) => { refresh = resolve }))
    }
    reject(Object.assign(new Error('保存标题失败'), { status: mode === 'network' ? 503 : 409 }))
    await flushPromises()
    expect(useDiagramStore().selectedHistoryKey).toBe('40:v1')
    expect(wrapper.get('[data-canvas]').text()).toBe(other.mermaidCode)
    expect(workbenchApi.fetchDiagramVersionsApi).toHaveBeenCalledTimes(calls + (mode === 'conflict' ? 1 : 0))
    if (mode === 'leave') {
      expect(wrapper.text()).not.toContain('保存标题失败')
      expect(wrapper.find(input).exists()).toBe(false)
      return
    }
    expect(wrapper.get('.notice.error').text()).toContain('保存标题失败')
    expect(wrapper.get('.notice.error').text()).toContain('#41')
    expect((wrapper.get(input).element as HTMLInputElement).value).toBe('Orders')
    expect(diagramApi.saveDiagramApi).toHaveBeenCalledTimes(1)
    if (mode === 'conflict') {
      await wrapper.get(input).trigger('keydown.enter')
      expect(diagramApi.saveDiagramApi).toHaveBeenCalledTimes(1)
      refresh([newer, current, other])
      await flushPromises()
      expect((wrapper.get(input).element as HTMLInputElement).value).toBe('Orders')
      diagramApi.saveDiagramApi.mockResolvedValueOnce({ ...newer, title: 'Orders', version: 3 })
      await wrapper.get(input).trigger('keydown.enter')
      await flushPromises()
      expect(diagramApi.saveDiagramApi).toHaveBeenLastCalledWith('1', '41', { title: 'Orders', version: 2 })
      expect(useDiagramStore().selectedHistoryKey).toBe('40:v1')
    }
  })

  it('protects the target editor while renaming and refreshing a conflicted version', async () => {
    const current = { ...original, id: '41' }
    const newer = { ...current, version: 2, title: 'Remote' }
    let reject!: (cause: Error) => void
    let refresh!: (versions: unknown) => void
    diagramApi.fetchDiagramApi.mockResolvedValueOnce(current)
    diagramApi.saveDiagramApi.mockReturnValueOnce(new Promise((_, fail) => { reject = fail }))
    const wrapper = workspace()
    await flushPromises()
    workbenchApi.fetchDiagramVersionsApi.mockReturnValueOnce(new Promise((resolve) => { refresh = resolve }))
    await wrapper.get('[aria-label="改名图表 #41"]').trigger('click')
    const title = wrapper.get('input[aria-label="图表标题"]')
    await title.setValue('Orders')
    await title.trigger('keydown.enter')
    const editor = wrapper.get('.editor-card textarea')
    expect(editor.attributes('readonly')).toBeDefined()
    reject(Object.assign(new Error('冲突'), { status: 409 }))
    await flushPromises()
    expect(editor.attributes('readonly')).toBeDefined()
    expect(wrapper.get('.editor-card button.btn-primary').attributes('disabled')).toBeDefined()
    refresh([newer, current])
    await flushPromises()
    expect(useDiagramStore().dirty).toBe(false)
    expect((title.element as HTMLInputElement).value).toBe('Orders')
    diagramApi.fetchDiagramVersionApi.mockResolvedValueOnce(newer)
    await wrapper.get('.history-select').setValue('41:v2')
    await flushPromises()
    expect(editor.attributes('readonly')).toBeUndefined()
  })

  it('removes deleted diagrams on catalog refresh, including an empty response', async () => {
    const current = { ...original, id: '41' }
    const other = { ...current, id: '40' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...current, versions: [current, other] })
    const wrapper = workspace()
    await flushPromises()
    const store = useDiagramStore()
    await wrapper.get('[aria-label="改名图表 #40"]').trigger('click')
    workbenchApi.fetchDiagramVersionsApi.mockResolvedValueOnce([current]).mockResolvedValueOnce([])
    await store.loadHistoryCatalog('1')
    expect(wrapper.find('option[value="40:v1"]').exists()).toBe(false)
    expect(wrapper.find('input[aria-label="图表标题"]').exists()).toBe(false)
    expect(store.latestHistoryKey).toBe('41:v1')
    await store.loadHistoryCatalog('1')
    expect(store.historyList).toEqual([])
    expect(store.latestHistoryKey).toBe('')
    expect(wrapper.find('.manage-diagrams').exists()).toBe(false)
  })

  it.each(['catalog', 'rename'])('keeps both a concurrent generation and a rename when %s arrives last', async (last) => {
    const current = { ...original, id: '41' }
    const other = { ...current, id: '42', title: 'New chart' }
    let save!: (value: unknown) => void
    let refresh!: (value: unknown) => void
    let task!: (value: unknown) => void
    diagramApi.fetchDiagramApi.mockResolvedValueOnce(current)
    diagramApi.saveDiagramApi.mockReturnValueOnce(new Promise((resolve) => { save = resolve }))
    diagramApi.submitDiagramAnalysisApi.mockResolvedValueOnce(8)
    projectApi.fetchTaskApi.mockReturnValueOnce(new Promise((resolve) => { task = resolve }))
    const wrapper = workspace()
    await flushPromises()
    workbenchApi.fetchDiagramVersionsApi.mockReturnValueOnce(new Promise((resolve) => { refresh = resolve }))
    await wrapper.findAll('button').find((button) => button.text() === '生成图表')!.trigger('click')
    await flushPromises()
    await wrapper.get('[aria-label="改名图表 #41"]').trigger('click')
    const title = wrapper.get('input[aria-label="图表标题"]')
    await title.setValue('Orders')
    await title.trigger('keydown.enter')
    task({ id: 8, project_id: 1, task_type: 'diagram', status: 'success', progress: 100, diagram_id: 42 })
    await flushPromises()
    expect(useDiagramStore().catalogLoading).toBe(true)
    if (last === 'rename') {
      refresh([other, current])
      await flushPromises()
    }
    save({ ...current, title: 'Orders', version: 2 })
    await flushPromises()
    if (last === 'catalog') {
      refresh([other, current])
      await flushPromises()
    }
    const store = useDiagramStore()
    expect(store.historyList.map((entry) => entry.historyKey)).toEqual(['42:v1', '41:v2', '41:v1'])
    expect(store.latestHistoryKey).toBe('42:v1')
    expect(store.selectedHistoryKey).toBe('41:v2')
    expect(wrapper.get('option[value="41:v2"]').text()).toContain('Orders')
    expect(wrapper.find('[aria-label="改名图表 #42"]').exists()).toBe(true)
  })

  it('renames another diagram using its latest version without switching the canvas', async () => {
    const current = { ...original, id: '41' }
    const other = { ...original, id: '40', title: 'Earlier', mermaidCode: 'flowchart TD\nX-->Y' }
    const saved = { ...other, title: 'Orders', version: 2 }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...current, versions: [current, other] })
    diagramApi.saveDiagramApi.mockResolvedValueOnce(saved)
    const wrapper = workspace()
    await flushPromises()
    const edit = '[aria-label="改名图表 #40"]'
    const title = 'input[aria-label="图表标题"]'
    await wrapper.get(edit).trigger('click')
    await wrapper.get(title).setValue(saved.title)
    await wrapper.get(title).trigger('keydown.enter')
    await flushPromises()
    expect(diagramApi.saveDiagramApi).toHaveBeenCalledWith('1', '40', { title: saved.title, version: 1 })
    expect(useDiagramStore().selectedHistoryKey).toBe('41:v1')
    expect(wrapper.get('[data-canvas]').text()).toBe(current.mermaidCode)
    await wrapper.get(edit).trigger('click')
    expect((wrapper.get(title).element as HTMLInputElement).value).toBe(saved.title)
  })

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

  it('keeps all indexed functions available for diagrams but restricts test scenarios to Python', async () => {
    const api = await vi.importActual<typeof import('@/api/workbench')>('@/api/workbench')
    const { requestData } = await import('@/api/http')
    const rows = ['Pay.vue', 'Pay.ts', 'Pay.TSX', 'pay.py', 'legacy'].map((file_path, i) => ({
      id: i + 1, name: 'pay', file_path, start_line: 1, end_line: 2, source_revision: 'A', hash: 'h',
    }))
    vi.mocked(requestData).mockResolvedValueOnce(rows).mockResolvedValueOnce(rows)
    expect((await api.fetchScenarioFunctions('1')).map((fn) => fn.filePath)).toEqual(['pay.py', 'legacy'])
    workbenchApi.fetchFunctionsApi.mockResolvedValueOnce(await api.fetchFunctionsApi('1'))
    const wrapper = workspace()
    await flushPromises()
    const picker = wrapper.get('.function-picker')
    for (const row of rows) {
      await picker.get('select').setValue(String(row.id))
      const unsupported = row.id <= 3
      expect(picker.get('button').attributes('disabled') !== undefined).toBe(unsupported)
      expect(picker.text().includes('测试场景仅支持 Python 函数')).toBe(unsupported)
      expect(wrapper.findAll('button').find((b) => b.text() === '生成当前函数图')!.attributes('disabled')).toBeUndefined()
    }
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
      workbenchApi.fetchDiagramVersionsApi.mockResolvedValue([b])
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

  it('refreshes the tree and functions on confirmed sync even when fetching task details fails', async () => {
    const wrapper = workspace()
    await flushPromises()
    useTaskStore().record('1', 30, 'diagram', 'success', 100, '上个任务')
    projectApi.syncProjectApi.mockResolvedValueOnce({ task_id: 700, status: 'success', progress: 100 })
    projectApi.fetchTaskApi.mockRejectedValueOnce(new Error('offline'))
    projectApi.fetchProjectTreeApi.mockResolvedValueOnce([{ id: 'p', type: 'file', path: 'new.vue', name: 'new.vue' }])
    await wrapper.findAll('button').find((button) => button.text() === '同步代码')!.trigger('click')
    await flushPromises()
    expect(useProjectStore().fileTree.map((node) => node.path)).toEqual(['new.vue'])
    expect(workbenchApi.fetchFunctionsApi).toHaveBeenCalledTimes(2)
    expect(diagramApi.fetchDiagramApi).toHaveBeenCalledTimes(2)
    expect(useTaskStore().currentTask).toMatchObject({ taskId: '700', status: 'success', type: 'sync' })
    expect(wrapper.get('.progress-header').text()).not.toContain('进度查询失败')
  })

  it.each(['submit', 'details'])('keeps newer diagram progress after a slow sync %s response', async (delay) => {
    const wrapper = workspace()
    await flushPromises()
    const synced = { task_id: 700, status: 'success', progress: 100 }
    let finish!: () => void
    const pending = new Promise<void>((resolve) => { finish = resolve })
    projectApi.syncProjectApi.mockImplementationOnce(async () => {
      if (delay === 'submit') await pending
      return synced
    })
    projectApi.fetchTaskApi.mockReset().mockImplementation(async (id) => {
      if (id === '701') {
        return { id: 701, project_id: 1, task_type: 'diagram', status: 'failed', progress: 72, message: '生成失败' }
      }
      if (delay === 'details') await pending
      return { ...synced, id: 700, project_id: 1, task_type: 'sync', message: '同步详情' }
    })
    await wrapper.findAll('button').find((button) => button.text() === '同步代码')!.trigger('click')
    await flushPromises()
    diagramApi.submitDiagramAnalysisApi.mockResolvedValueOnce(701)
    await wrapper.findAll('button').find((button) => button.text() === '生成图表')!.trigger('click')
    await flushPromises()
    expect(useTaskStore().currentTask?.taskId).toBe('701')
    finish()
    await flushPromises()
    expect(useTaskStore().currentTask).toMatchObject({ taskId: '701', status: 'error', progress: 72 })
    expect(useTaskStore().taskHistory.find((t) => t.taskId === '700')?.message).toBe('同步详情')
    expect(projectApi.fetchProjectTreeApi).toHaveBeenCalledTimes(2)
  })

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

  it('shows no connection warning or active polling when the workspace has no task', async () => {
    const wrapper = workspace()
    await flushPromises()
    const header = wrapper.get('.progress-header').text()
    expect(header).toContain('暂无当前任务')
    expect(header).not.toMatch(/disconnected|连接|轮询中/)
    expect(projectApi.fetchTaskApi).not.toHaveBeenCalled()
  })

  it.each(['slow', 'failed', 'switched'])('tracks generation independently of the first diagram (%s)', async (mode) => {
    const id = mode === 'switched' ? '2' : '1'
    let finish!: (value: unknown) => void
    if (mode === 'slow') diagramApi.fetchDiagramApi.mockReturnValueOnce(new Promise(() => {}))
    if (mode === 'failed') diagramApi.fetchDiagramApi.mockRejectedValueOnce(new Error('图表加载失败'))
    const wrapper = workspace()
    await flushPromises()
    if (mode === 'switched') {
      projectApi.fetchProjectApi.mockResolvedValueOnce({ ...project, id })
      diagramApi.fetchDiagramApi.mockRejectedValueOnce(new Error('目标图加载失败'))
      routeState.params.projectId = id
      await flushPromises()
    }
    diagramApi.submitDiagramAnalysisApi.mockResolvedValueOnce(8)
    projectApi.fetchTaskApi.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    diagramApi.fetchDiagramByIdApi.mockResolvedValueOnce({ ...original, id: '42', projectId: id })
    await wrapper.findAll('button').find((button) => button.text() === '生成图表')!.trigger('click')
    await flushPromises()
    expect(wrapper.get('.progress-header').text()).toContain('轮询中')
    finish({ id: 8, project_id: Number(id), task_type: 'diagram', status: 'success', progress: 100, diagram_id: 42 })
    await flushPromises()
    expect(wrapper.get('.progress-header').text()).toContain('100%')
    expect(useTaskStore().currentTask?.projectId).toBe(id)
    expect(useDiagramStore().selectedHistoryKey).toBe('42:v1')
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
    expect(wrapper.get('.progress-header').text()).toContain('轮询中')
    expect(generate.attributes('disabled')).toBeUndefined()
    expect(diagramApi.fetchDiagramByIdApi).not.toHaveBeenCalled()
    finish({ id: 8, project_id: 1, task_type: 'diagram', status: 'success', progress: 100, message: '图表生成成功', diagram_id: 42 })
    await flushPromises()
    expect(projectApi.fetchTaskApi).toHaveBeenCalledWith('8', expect.any(AbortSignal))
    expect(diagramApi.fetchDiagramByIdApi).toHaveBeenCalledWith(42)
    expect(useDiagramStore().currentDiagram?.id).toBe('42')
    expect(useTaskStore().currentTask?.taskId).toBe('8')
    expect(useTaskStore().currentTask?.status).toBe('success')
    expect(wrapper.get('.progress-header').text()).not.toMatch(/轮询中|断开|disconnected/)
    expect(wrapper.get('.progress-card').text()).toContain('执行完成')
  })

  it.each(['before', 'after'])('tracks the current task when it finishes %s the next submission fails', async (when) => {
    let finish!: (task: unknown) => void
    let fail!: (reason: Error) => void
    diagramApi.submitDiagramAnalysisApi.mockResolvedValueOnce(8)
      .mockImplementationOnce(() => new Promise((_, reject) => { fail = reject }))
    projectApi.fetchTaskApi.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    const wrapper = workspace()
    await flushPromises()
    const generate = wrapper.findAll('button').find((button) => button.text() === '生成图表')!
    await generate.trigger('click')
    await flushPromises()
    await generate.trigger('click')
    const complete = () => finish({ id: 8, project_id: 1, task_type: 'diagram', status: 'success', progress: 100, diagram_id: 42 })
    if (when === 'before') complete()
    await flushPromises()
    fail(new Error('提交失败'))
    await flushPromises()
    if (when === 'after') complete()
    await flushPromises()
    expect(wrapper.text()).toContain('提交失败')
    expect(wrapper.get('.progress-header').text()).toContain('执行完成')
    expect(wrapper.get('.progress-header').text()).toContain('100%')
    expect(useTaskStore().currentTask).toEqual(useTaskStore().taskHistory[0])
    expect(wrapper.get('.analysis-task').text()).toContain('打开图表 #42')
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
      expect(wrapper.get('.progress-header').text()).toContain('轮询中')

      for (const delay of [1000, 1000, 2000, 4000]) await vi.advanceTimersByTimeAsync(delay)
      expect(projectApi.fetchTaskApi).toHaveBeenCalledTimes(5)
      expect(wrapper.get('.progress-header').text()).toContain('查询中断')
      expect(wrapper.get('.progress-header').text()).not.toContain('轮询中')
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

  it.each(['select', 'open', 'saved'])('does not resurrect a deleted target on a late %s response', async (key) => {
    const a = { ...original, id: '41' }, b = { ...original, id: '42', mermaidCode: 'flowchart TD\nX-->Y' }
    workbenchApi.fetchDiagramVersionsApi.mockRejectedValueOnce(new Error('offline'))
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...a, versions: [a, b] })
    const w = workspace()
    await flushPromises()
    const store = useDiagramStore()
    let finish!: (x: unknown) => void
    const delayed = new Promise((resolve) => { finish = resolve })
    let opened: Promise<boolean> | undefined
    if (key === 'select') {
      diagramApi.fetchDiagramVersionApi.mockReturnValueOnce(delayed)
      await w.get('.history-select').setValue('42:v1')
    } else if (key === 'saved') {
      await w.get('.editor-card textarea').setValue('flowchart TD\nC-->D')
      await flushPromises()
      diagramApi.saveDiagramApi.mockReturnValueOnce(delayed)
      await action(w, '保存').trigger('click')
      expect(store.saving).toBe(true)
    } else {
      diagramApi.fetchDiagramByIdApi.mockReturnValueOnce(delayed)
      opened = store.openDiagram('1', 42, () => true, 1, { manual: true })
    }
    await flushPromises()
    workbenchApi.fetchDiagramVersionsApi.mockResolvedValueOnce(key === 'saved' ? [b] : [a])
    await w.get('[aria-label="重试加载历史图表"]').trigger('click')
    await flushPromises()
    finish(key === 'saved' ? { ...a, version: 2, mermaidCode: 'flowchart TD\nC-->D' } : { ...b, versions: [a, b] })
    if (opened) expect(await opened).toBe(false)
    await flushPromises()
    expect(store.currentDiagram?.id).toBe('41')
    expect(store.historyList.map((entry) => entry.id)).toEqual([key === 'saved' ? '42' : '41'])
    if (key === 'saved') {
      expect(store.currentRemoved).toBe(true)
      expect(store.editorContent).toContain('C-->D')
      expect(action(w, '保存').attributes('disabled')).toBeDefined()
      await action(w, '保存').trigger('click')
      expect(diagramApi.saveDiagramApi).toHaveBeenCalledTimes(1)
    }
  })

  it('merges a successful save after a newer directory that still had its base version', async () => {
    const a = { ...original, id: '41' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...a, versions: [a] })
    const w = workspace()
    await flushPromises()
    const store = useDiagramStore()
    await w.get('.editor-card textarea').setValue('flowchart TD\nC-->D')
    await flushPromises()
    let finish!: (data: unknown) => void
    diagramApi.saveDiagramApi.mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
    await action(w, '保存').trigger('click')
    workbenchApi.fetchDiagramVersionsApi.mockResolvedValueOnce([a])
    await store.loadHistoryCatalog('1')
    finish({ ...a, version: 2, mermaidCode: store.editorContent })
    await flushPromises()
    expect(store.selectedHistoryKey).toBe('41:v2')
    expect(store.latestHistoryKey).toBe('41:v2')
    expect(store.historyList.map((entry) => entry.version)).toEqual([2, 1])
  })

  it('shows incomplete business context and preserves the warning in Markdown', async () => {
    const reason = 'Provider 上下文已省略部分源码，未展示证据不能作为完整业务依据；目标代码证据不足，请结合完整源码核对'
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...original, id: '19',
      generationMetadata: { generationMode: 'business', qualityStatus: 'unverified', reason } })
    const w = workspace()
    await flushPromises()
    await action(w, '导出').trigger('click')
    await w.getComponent(ExportDialog).findAll('button').find((b) => b.text() === 'MARKDOWN')!.trigger('click')
    for (const text of [w.text(), vi.mocked(downloadText).mock.calls[0][0]]) {
      expect(text).toContain('省略部分源码')
      expect(text).toContain('目标代码证据不足')
    }
  })

  it.each(['save','rename'])('handles catalog deletion after the %s response arrived first', async kind => {
    const a = { ...original, id: '41' }, b = { ...original, id: '42' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...a, versions: [a, b] })
    workspace()
    await flushPromises()
    const store = useDiagramStore()
    let done!: (value: unknown) => void, refresh!: (value: unknown) => void
    diagramApi.saveDiagramApi.mockReturnValueOnce(new Promise(resolve => { done = resolve }))
    workbenchApi.fetchDiagramVersionsApi.mockReturnValueOnce(new Promise(resolve => { refresh = resolve }))
    const saving = store.saveDiagram('1', kind === 'rename' ? { id: '41', version: 1, title: 'New' } : undefined)
    const catalog = store.loadHistoryCatalog('1')
    done({ ...a, version: 2, title: 'New' })
    await saving
    refresh([b])
    await catalog
    expect(store.currentRemoved).toBe(true)
    expect(store.historyList.map(item => item.id)).toEqual(['42'])
    expect(await store.openDiagram('1', 41, () => true, 2, { manual: true })).toBe(false)
  })

  it('does not drop the context warning on an edited chart', async () => {
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...original,
      generationMetadata: { generationMode: 'edited', reason: '手工编辑。模型上下文已省略部分源码。目标代码证据不足。' } })
    const w = workspace()
    await flushPromises()
    expect(w.text()).toContain('省略部分源码')
    expect(w.text()).toContain('目标代码证据不足')
  })

  it('never opens a stale latest version on a newer catalog response', async () => {
    const a = { ...original, id: '41' }, latest = { ...a, version: 2, mermaidCode: 'flowchart TD\nX-->Y' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...a, versions: [a] })
    workspace()
    await flushPromises()
    const store = useDiagramStore()
    let finish!: (x: unknown) => void
    diagramApi.fetchDiagramApi.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const loading = store.openDiagram('1', null, () => true, undefined, { manual: true })
    workbenchApi.fetchDiagramVersionsApi.mockResolvedValueOnce([latest, a])
    await store.loadHistoryCatalog('1')
    diagramApi.fetchDiagramVersionApi.mockResolvedValueOnce(latest)
    finish(a)
    expect(await loading).toBe(true)
    expect(store.selectedHistoryKey).toBe('41:v2')
    expect(store.editorContent).toBe(latest.mermaidCode)
  })

  it('uses the newer catalog when an old default chart arrives after sync', async () => {
    const base = { ...original, id: '41' }, stale = { ...original, id: '42' }
    const fresh = { ...stale, version: 2, mermaidCode: 'flowchart TD\nNew-->Result' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...base, versions: [base] })
    workbenchApi.fetchDiagramVersionsApi.mockRejectedValueOnce(new Error('offline'))
    const w = workspace()
    await flushPromises()
    const store = useDiagramStore()
    let finish!: (data: unknown) => void
    diagramApi.fetchDiagramApi.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    await startSync(w)
    expect(diagramApi.fetchDiagramApi).toHaveBeenCalledTimes(2)
    workbenchApi.fetchDiagramVersionsApi.mockResolvedValueOnce([fresh, stale, base])
    await w.get('[aria-label="重试加载历史图表"]').trigger('click')
    await flushPromises()
    expect(store.latestHistoryKey).toBe('42:v2')
    diagramApi.fetchDiagramVersionApi.mockResolvedValueOnce(fresh)
    finish({ ...stale, versions: [stale, base] })
    await flushPromises()
    expect(store.selectedHistoryKey).toBe('42:v2')
    expect(store.isViewingHistory).toBe(false)
    expect(store.editorContent).toBe(fresh.mermaidCode)
  })

  const located = {
    ...original, id: '41', mermaidCode: 'flowchart TD\nA["A"]-->B', codeVersion: 'v1',
    sourceMap: { A: { nodeId: 'A', objectLabel: 'A', filePath: 'a.py', codeVersion: 'v1', code: 'x=call()', startLine: 1, endLine: 1 } },
  }

  it.each([false, true])('waits for draft mapping before Markdown export, changed=%s', async (changed) => {
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...located, versions: [located] })
    let finish!: (data: unknown) => void
    diagramApi.previewDiagramMappingApi.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const w = workspace()
    await flushPromises()
    await w.get('.editor-card textarea').setValue('flowchart LR\nA["A"]-->B')
    await flushPromises()
    await action(w, '导出').trigger('click')
    await action(w, 'MARKDOWN').trigger('click')
    expect(downloadText).not.toHaveBeenCalled()
    expect(diagramApi.previewDiagramMappingApi).toHaveBeenCalledTimes(1)
    if (changed) {
      diagramApi.previewDiagramMappingApi.mockResolvedValueOnce({})
      await w.get('.editor-card textarea').setValue('flowchart LR\nA["other"]-->B')
    }
    finish(located.sourceMap)
    await flushPromises()
    if (changed) {
      expect(downloadText).not.toHaveBeenCalled()
      expect(w.text()).toContain('无法保留 1 处源码定位')
    } else {
      expect(downloadText).toHaveBeenCalledTimes(1)
      expect(vi.mocked(downloadText).mock.calls[0][0]).toContain('a.py')
    }
  })

  it('distinguishes a failed draft check and confirms location loss before saving', async () => {
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...located, versions: [located] })
    diagramApi.previewDiagramMappingApi.mockRejectedValueOnce(new Error('offline')).mockResolvedValueOnce({})
    const w = workspace()
    await flushPromises()
    await w.get('.editor-card textarea').setValue('flowchart LR\nA["B"]-->B')
    await flushPromises()
    expect(w.text()).toContain('草稿源码定位核验失败')
    await action(w, '重新核验').trigger('click')
    await flushPromises()
    expect(w.text()).toContain('无法保留 1 处源码定位')
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(false)
    await action(w, '保存').trigger('click')
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('1 处源码定位'))
    expect(diagramApi.saveDiagramApi).not.toHaveBeenCalled()
    await action(w, '导出').trigger('click')
    await action(w, 'MARKDOWN').trigger('click')
    await flushPromises()
    expect(vi.mocked(downloadText).mock.calls[0][0]).toContain('当前草稿没有已核验的源码定位')
  })

  it('shows the outdated warning again for a different chart', async () => {
    const base = { ...original, id: '41', outdated: true }, next = { ...base, id: '51' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...base, versions: [base, next] })
    const w = workspace()
    await flushPromises()
    await w.findAll('.warning').find(e => e.text().includes('当前图表已过期'))!.get('button').trigger('click')
    expect(w.text()).not.toContain('当前图表已过期')
    diagramApi.fetchDiagramVersionApi.mockResolvedValueOnce(next)
    await w.get('select[aria-label="图表版本"]').setValue('51:v1')
    await flushPromises()
    expect(useDiagramStore().selectedHistoryKey).toBe('51:v1')
    expect(w.text()).toContain('当前图表已过期')
  })

  it('clears a typed function when the project changes', async () => {
    const w = workspace()
    await flushPromises()
    await w.get('input[aria-label="函数（可选）"]').setValue('old.py::entry')
    projectApi.fetchProjectApi.mockResolvedValueOnce({ ...project, id: '2' })
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...original, id: '51', projectId: '2' })
    routeState.params.projectId = '2'
    await flushPromises()
    diagramApi.submitDiagramAnalysisApi.mockRejectedValueOnce(new Error('offline'))
    await action(w, '生成图表').trigger('click')
    await flushPromises()
    expect(diagramApi.submitDiagramAnalysisApi.mock.calls[0][0]).toBe('2')
    expect(diagramApi.submitDiagramAnalysisApi.mock.calls[0][1].selectedFunction).toBeUndefined()
  })

  it('keeps retry for an interrupted task after four newer submissions', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] })
    try {
      const w = workspace()
      await flushPromises()
      let id = 60
      diagramApi.submitDiagramAnalysisApi.mockImplementation(async () => ++id)
      projectApi.fetchTaskApi.mockReset().mockImplementation(async (s) => {
        if (s === '61') throw new Error('Network Error')
        return { id: +s, project_id: 1, task_type: 'diagram', status: 'failed', progress: 100 }
      })
      await action(w, '生成图表').trigger('click')
      await flushPromises()
      for (const delay of [1000, 2000, 4000]) await vi.advanceTimersByTimeAsync(delay)
      expect(w.text()).toContain('重查任务状态')
      for (let i = 0; i < 4; i++) {
        await action(w, '生成图表').trigger('click')
        await flushPromises()
      }
      expect(w.text()).toContain('重查任务状态')
      projectApi.fetchTaskApi.mockResolvedValueOnce({ id: 61, project_id: 1, task_type: 'diagram', status: 'failed', progress: 100 })
      await action(w, '重查任务状态').trigger('click')
      await flushPromises()
      expect(projectApi.fetchTaskApi.mock.calls.at(-1)?.[0]).toBe('61')
      expect(w.text()).not.toContain('重查任务状态')
    } finally {
      vi.useRealTimers()
    }
  })

  it('isolates deletion locks and late completions across projects', async () => {
    const base = { ...original, id: '41' }
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...base, versions: [base] })
    vi.spyOn(window, 'confirm').mockReturnValue(true)
    const w = workspace()
    await flushPromises()
    let finish!: (data: unknown) => void
    diagramApi.removeDiagramApi.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    await action(w, '删除图 #41').trigger('click')
    const other = { ...base, id: '51', projectId: '2' }
    projectApi.fetchProjectApi.mockResolvedValueOnce({ ...project, id: '2' })
    diagramApi.fetchDiagramApi.mockResolvedValueOnce({ ...other, versions: [other] })
    routeState.params.projectId = '2'
    await flushPromises()
    expect(useDiagramStore().currentDiagram?.id).toBe('51')
    expect(w.get('.editor-card textarea').attributes('readonly')).toBeUndefined()
    expect(action(w, '删除图 #51').attributes('disabled')).toBeUndefined()
    let fail!: (reason: Error) => void
    diagramApi.removeDiagramApi.mockReturnValueOnce(new Promise((_, reject) => { fail = reject }))
    await action(w, '删除图 #51').trigger('click')
    finish({ id: 41, deleted: true })
    await flushPromises()
    expect(w.get('.editor-card textarea').attributes('readonly')).toBeDefined()
    fail(new Error('offline'))
    await flushPromises()
    expect(w.get('.editor-card textarea').attributes('readonly')).toBeUndefined()
  })
})
