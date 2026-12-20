import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { unzipSync, strFromU8 } from 'fflate'
import ScenarioStartView from './ScenarioStartView.vue'
import ScenarioView from './ScenarioView.vue'
import { friendlyInputs, titleOf } from '@/utils/scenarioSummary'
import { prepareUpload } from '@/utils/scenarioUpload'
import { createProjectApi, parseProjectApi } from '@/api/project'
import type { Scenario } from '@/api/scenarios'

const functions = vi.hoisted(() => vi.fn())
const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }))
const query = vi.hoisted(() => ({ start: '1', from: 'test' } as Record<string, string>))
const api = vi.hoisted(() => ({ list: vi.fn(), generate: vi.fn(), save: vi.fn() }))
vi.mock('vue-router', () => ({
  useRouter: () => router,
  onBeforeRouteLeave: vi.fn(),
  useRoute: () => ({ params: { projectId: '42' }, query }),
}))
vi.mock('@/api/project', () => ({
  createProjectApi: vi.fn(async () => ({ id: '42' })),
  parseProjectApi: vi.fn(async () => ({ status: 'success' })),
  fetchProjectsApi: vi.fn(async () => ({ list: [] })),
}))
vi.mock('@/api/workbench', () => ({
  fetchScenarioFunctions: functions,
}))
vi.mock('@/api/scenarios', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/scenarios')>()),
  scenarioApi: () => api,
}))
function file(name: string, code = 'def check(): return 1') {
  const data = new TextEncoder().encode(code)
  return Object.assign(new File([data], name), { arrayBuffer: async () => data.buffer })
}
function bytes(blob: Blob) {
  return new Promise<Uint8Array>((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => resolve(new Uint8Array(reader.result as ArrayBuffer))
    reader.onerror = reject
    reader.readAsArrayBuffer(blob)
  })
}

describe('测试入口', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    for (const key of Object.keys(query)) delete query[key]
    Object.assign(query, {start: '1', from: 'test'})
    functions.mockResolvedValue([
      {id: '2', name: 'login', filePath: 'business.py', startLine: 1, version: 'v1', hash: 'a'},
      {id: '3', name: 'login', filePath: 'business.py', startLine: 7, version: 'v1', hash: 'b'},
    ])
  })
  it('将拖入的两个 Python 文件打包，解析后直接去生成，不要求填写项目名', async () => {
    const wrapper = mount(ScenarioStartView)
    await wrapper.get('.zone').trigger('drop', {
      dataTransfer: { files: [file('a.py'), file('另一个.py', 'def f(): return "中文"')] },
    })
    await vi.waitFor(() => expect(router.push).toHaveBeenCalledTimes(1))
    expect(createProjectApi).toHaveBeenCalledTimes(1)
    const zip = vi.mocked(createProjectApi).mock.calls[0][0].zipFile!
    const content = unzipSync(await bytes(zip))
    expect(Object.keys(content)).toEqual(['a.py', '另一个.py'])
    expect(strFromU8(content['另一个.py'])).toContain('中文')
    expect(parseProjectApi).toHaveBeenCalledWith('42')
    expect(router.push).toHaveBeenCalledWith({
      path: '/workspace/42/scenarios',
      query: { start: '1', from: 'test' },
    })
    wrapper.unmount()
  })
  it('单个 ZIP 直接使用，冲突文件不会覆盖', async () => {
    const zip = file('project.zip')
    expect(await prepareUpload([zip])).toBe(zip)
    await expect(prepareUpload([file('a.py'), file('a.py')])).rejects.toThrow('冲突')
    await expect(prepareUpload([file('a.py'), zip])).rejects.toThrow('请拖入')
  })
  it('无效格式留在上传页并显示原因', async () => {
    const wrapper = mount(ScenarioStartView)
    await wrapper.get('.zone').trigger('drop', { dataTransfer: { files: [file('demo.txt')] } })
    await flushPromises()
    expect(wrapper.get('[role=alert]').text()).toContain('.py')
    expect(createProjectApi).not.toHaveBeenCalled()
    wrapper.unmount()
  })
  it.each([true, false])('旧索引编号复用时只接受唯一的目标函数（唯一=%s）', async unique => {
    const fn = (id: string, name: string, version: string, hash: string) =>
      ({id, name, version, hash, filePath: 'business.py', startLine: Number(id)})
    const previous = [fn('1', 'login', 'v1', 'l'), fn('2', 'register', 'v1', 'r')]
    const next = [fn('2', 'pay', 'v2', 'p'), fn('3', 'register', 'v2', 'new')]
    if (!unique) next.push(fn('4', 'register', 'v2', 'other'))
    functions.mockResolvedValueOnce(previous).mockResolvedValueOnce(next)
    const list = (f: typeof previous[number]) => ({items: [], version: f.version, ai_available: false,
      example: false, function: {symbol_id: Number(f.id), name: f.name, file: f.filePath, start: f.startLine, hash: f.hash}})
    api.generate.mockResolvedValue({added: 0, duplicates: 0})
    api.list.mockResolvedValueOnce(list(previous[0])).mockResolvedValueOnce(list(previous[0]))
      .mockRejectedValueOnce(Object.assign(new Error('索引变化'), {status: 409}))
      .mockResolvedValue(list(next[1]))
    const wrapper = mount(ScenarioView)
    await flushPromises()
    await wrapper.get('[aria-label="当前函数"]').setValue('2')
    await flushPromises()
    expect(api.list).toHaveBeenCalledWith('2', 'v1')
    expect(api.list).not.toHaveBeenCalledWith('2', 'v2')
    if (unique) {
      expect(api.list).toHaveBeenLastCalledWith('3', 'v2')
      expect(router.replace).toHaveBeenLastCalledWith({query: expect.objectContaining({fn:'3', name:'register', version:'v2'})})
    } else {
      expect(wrapper.get('[role=status]').text()).toContain('无法唯一定位')
      expect(wrapper.find('article').exists()).toBe(false)
      expect(wrapper.get('header button:last-child').attributes('disabled')).toBeDefined()
    }
    wrapper.unmount()
  })
  it('仅带旧编号的链接要求重选，禁止自动生成和导出', async () => {
    query.fn = '2'
    const wrapper = mount(ScenarioView)
    await flushPromises()
    expect(wrapper.get('[role=status]').text()).toContain('重新选择')
    expect(wrapper.get('header button:last-child').attributes('disabled')).toBeDefined()
    expect(api.list).not.toHaveBeenCalled()
    expect(api.generate).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('退出后重新打开可见草稿原文，编辑标题保留原文，填写失败时保留本地修改', async () => {
    const note = '缺少业务规则，请人工补充。'
    const item = {id:1, revision:1, confirmed:false, deleted:false, stale:false, defect:null,
      fields:{title:'支付', condition:'直接进入函数',inputs:'{}', expected:note, rule:'', start:1,end:1},
      source:{file:'business.py',name:'login',code:'def login(): return 1',start:1,end:1,line:1,end_line:1,
        behavior:'return 1',steps:[],version:'v1',suggestion:'',mode:'rules'}} as Scenario
    api.list.mockResolvedValue({function:{symbol_id:2,name:'login',file:'business.py',start:1,hash:'a'},
      version:'v1',items:[item],ai_available:false,example:false})
    for (let i=0; i<2; i++) {
      const wrapper = mount(ScenarioView)
      await flushPromises()
      expect((wrapper.get('.expectation textarea').element as HTMLTextAreaElement).value).toBe(note)
      await wrapper.get('article button.plain.right').trigger('click')
      await wrapper.get('.edit input').setValue('新标题')
      api.save.mockRejectedValueOnce(new Error('修订冲突'))
      await wrapper.get('.buttons.draft button:last-child').trigger('click')
      await flushPromises()
      expect(api.save).toHaveBeenLastCalledWith(item, expect.objectContaining({title:'新标题',expected:note}),false,false)
      expect(wrapper.get('[role=status]').text()).toContain('修订冲突')
      expect((wrapper.get('.edit input').element as HTMLInputElement).value).toBe('新标题')
      wrapper.unmount()
    }
  })

  it('进入后分离待核对与导出操作，明确确认后前进到下一条', async () => {
    const rows: Scenario[] = ['USER_NOT_FOUND', 'WRONG_PASSWORD'].map((result, i) => ({
      id: i + 1,
      confirmed: false,
      stale: false,
      deleted: false,
      revision: 1,
      defect: null,
      fields: {
        title: '路径 ' + (i + 1) + " · return '" + result + "'",
        condition: '条件',
        inputs: '{"account_found":false}',
        expected: '',
        rule: '',
        start: 1,
        end: 2,
      },
      source: {
        file: 'business.py',
        name: 'login',
        mode: 'rules',
        code: 'def login(account_found: bool, password_matches: bool):\n    return 1',
        line: 2,
        end_line: 2,
        start: 1,
        end: 2,
        behavior: "return '" + result + "'",
        steps: [],
        suggestion: '',
        version: 'v1',
      },
    }))
    const source = {
      ...rows[0].source,
      file: 'grades.py',
      name: 'grade',
      behavior: "return 'APPLIED'",
    }
    expect(friendlyInputs('{"total":88}', source)).toBe('total：88')
    expect(
      titleOf({
        ...rows[0],
        source,
        fields: { ...rows[0].fields, title: "路径 1 · return 'APPLIED'" },
      }),
    ).toBe("路径 1 · 返回 'APPLIED'")
    const data = { function: {symbol_id: 2, name: 'login', file: 'business.py', start: 1, hash: 'a'}, items: rows, version: 'v1', ai_available: false, example: false }
    api.list
      .mockResolvedValueOnce({ ...data, items: [] })
      .mockResolvedValueOnce(data)
      .mockResolvedValueOnce({ ...data, items: [{ ...rows[0], fields: { ...rows[0].fields, expected: '拒绝登录' }, confirmed: true }, rows[1]] })
    const wrapper = mount(ScenarioView)
    Object.assign(wrapper.element, { scrollTo: vi.fn() })
    await flushPromises()
    const settings = wrapper.get('dialog')
    Object.assign(settings.element, { close: vi.fn() })
    for (const mode of ['ai', 'assisted']) {
      expect(settings.get('option[value="' + mode + '"]').attributes('disabled')).toBeUndefined()
      await settings.get('select').setValue(mode)
      api.generate.mockRejectedValueOnce(new Error('模型未启用或缺少 LLM_API_KEY'))
      await settings.get('button.primary').trigger('click')
      await flushPromises()
      expect(api.generate).toHaveBeenLastCalledWith('2', 'v1', mode)
      expect(wrapper.get('[role=status]').text()).toContain('LLM_API_KEY')
    }
    expect(api.generate).toHaveBeenCalledWith('2', 'v1', 'rules')
    expect(wrapper.get('article h2').text()).toBe('用户不存在')
    expect(wrapper.find('aside input[type=checkbox]').exists()).toBe(false)
    expect(wrapper.find('.code').exists()).toBe(false)
    await wrapper.get('.expectation textarea').setValue('缺乏业务预期建议')
    await wrapper.get('.expectation input').setValue(true)
    expect(wrapper.get('footer .primary').attributes('disabled')).toBeDefined()
    await wrapper.get('.expectation textarea').setValue('拒绝登录')
    expect((wrapper.get('.expectation input').element as HTMLInputElement).checked).toBe(false)
    expect(wrapper.get('footer .primary').attributes('disabled')).toBeDefined()
    await wrapper.get('.expectation input').setValue(true)
    await wrapper.get('footer .primary').trigger('click')
    await flushPromises()
    expect(api.save).toHaveBeenCalledWith(
      rows[0],
      expect.objectContaining({ expected: '拒绝登录' }),
      true,
      true,
    )
    expect(wrapper.get('article h2').text()).toBe('密码错误')
    expect(wrapper.get('progress').attributes('value')).toBe('1')
    const selector = wrapper.get('select[aria-label="当前函数"]')
    expect(selector.text()).toContain('第 7 行')
    const setter = { ...rows[1], id: 77, source: { ...rows[1].source,
      start: 7, end: 10, line: 10, end_line: 10, code: 'def login(x):\n    if x:\n        return 1\n    return 2',
      steps: [{ test: 'x', taken: false, line: 8 }] },
      fields: { ...rows[1].fields, title: '写入', start: 10, end: 10, expected: '拒绝登录' } }
    api.list.mockResolvedValueOnce({ ...data, function: {...data.function, symbol_id: 3, start: 7, hash: 'b'}, items: [setter] })
    await selector.setValue('3')
    await flushPromises()
    expect(api.list).toHaveBeenLastCalledWith('3', 'v1')
    expect(wrapper.get('nav').text()).toContain('写入')
    expect(wrapper.get('nav').text()).not.toContain('密码错误')
    await wrapper.get('.expectation input').setValue(true)
    expect(wrapper.get('footer .primary').attributes('disabled')).toBeDefined()
    await wrapper.get('.warning button').trigger('click')
    expect(wrapper.findAll('.code .hit').map(line => line.get('span').text())).toEqual(['8','9','10'])
    expect((wrapper.get('.expectation input').element as HTMLInputElement).checked).toBe(false)
    wrapper.unmount()
  })
})
