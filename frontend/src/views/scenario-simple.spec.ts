import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { unzipSync, strFromU8 } from 'fflate'
import ScenarioStartView from './ScenarioStartView.vue'
import ScenarioView from './ScenarioView.vue'
import { friendlyInputs, titleOf } from '@/utils/scenarioSummary'
import { prepareUpload } from '@/utils/scenarioUpload'
import { createProjectApi, parseProjectApi } from '@/api/project'
import type { Scenario } from '@/api/scenarios'

const router = vi.hoisted(() => ({ push: vi.fn(), replace: vi.fn() }))
const api = vi.hoisted(() => ({ list: vi.fn(), generate: vi.fn(), save: vi.fn() }))
vi.mock('vue-router', () => ({
  useRouter: () => router,
  onBeforeRouteLeave: vi.fn(),
  useRoute: () => ({ params: { projectId: '42' }, query: { start: '1', from: 'test' } }),
}))
vi.mock('@/api/project', () => ({
  createProjectApi: vi.fn(async () => ({ id: '42' })),
  parseProjectApi: vi.fn(async () => ({ status: 'success' })),
  fetchProjectsApi: vi.fn(async () => ({ list: [] })),
}))
vi.mock('@/api/analysis', () => ({
  fetchFunctionsApi: async () => [{ id: '2', name: 'login', filePath: 'business.py' }],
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
    const data = { items: rows, version: 'v1', ai_available: false, example: false }
    api.list
      .mockResolvedValueOnce({ ...data, items: [] })
      .mockResolvedValueOnce(data)
      .mockResolvedValueOnce({ ...data, items: [{ ...rows[0], confirmed: true }, rows[1]] })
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
    await wrapper.get('.expectation textarea').setValue('拒绝登录')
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
    wrapper.unmount()
  })
})
