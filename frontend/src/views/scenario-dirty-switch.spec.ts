import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import ScenarioView from './ScenarioView.vue'
import type { Scenario } from '@/api/scenarios'
import type { FunctionItem } from '@/types'

const api = vi.hoisted(() => ({ list: vi.fn(), save: vi.fn(), generate: vi.fn() }))
const fetchFunctions = vi.hoisted(() => vi.fn())
const replace = vi.hoisted(() => vi.fn())
vi.mock('@/api/workbench', () => ({ fetchScenarioFunctions: fetchFunctions }))
vi.mock('@/api/scenarios', async original => ({
  ...(await original<typeof import('@/api/scenarios')>()), scenarioApi: () => api,
}))
vi.mock('vue-router', () => ({
  onBeforeRouteLeave: vi.fn(), useRoute: () => ({ params: { projectId: '42' }, query: {} }),
  useRouter: () => ({ replace }),
}))

const fn = (id: string, name: string, version = 'old', accessor = ''): FunctionItem => ({
  id, name, version, accessor, hash: name + accessor, filePath: 'business.py', startLine: Number(id),
})
const login = fn('1','login')
const register = fn('2','register')
const pay = fn('3','pay')
const note = '成功后进入首页'
const loginRow: Scenario = {
  id:101, revision:1, confirmed:false, stale:false, deleted:false, defect:null,
  fields:{ title:'登录', expected:'', condition:'直接进入函数', inputs:'{}', rule:'', start:1, end:1 },
  source:{ file:'business.py', name:'login', code:'def login(): return "OK"', start:1, end:1, line:1,
    end_line:1, version:'old', behavior:"return 'OK'", suggestion:'', mode:'rules', steps:[] },
}
const response = (f: FunctionItem) => ({
  function: { symbol_id:Number(f.id), file:f.filePath, name:f.name, start:f.startLine,
    accessor:f.accessor, hash:f.hash },
  items: f.name === 'login' ? [loginRow] : [], version:f.version, ai_available:false, example:false,
})
const conflict = () => Object.assign(new Error('索引已变化'), {status:409})
const revised = [fn('1','login','new'), fn('2','pay','new'), fn('3','register','new')]

async function setup(old = [login, register, pay], next = revised) {
  fetchFunctions.mockResolvedValueOnce(old).mockResolvedValue(next)
  api.list.mockImplementation(async (id:string, version:string) => {
    if (version === 'old' && id === login.id) return response(login)
    if (version === 'old') throw conflict()
    return response(next.find(f => f.id === id)!)
  })
  const view = mount(ScenarioView)
  await flushPromises()
  const selector = view.get('select[aria-label="当前函数"]')
  const dialog = view.findAll('dialog').find(d => d.text().includes('有未保存的修改'))!
  const element = dialog.element as HTMLDialogElement
  element.showModal = vi.fn()
  element.close = (value = '') => {
    element.returnValue = value
    element.dispatchEvent(new Event('close'))
  }
  await view.get('.expectation textarea').setValue(note)
  const choose = async (id:string, decision:string) => {
    await selector.setValue(id)
    await dialog.findAll('button').find(b => b.text() === decision)!.trigger('click')
    await flushPromises()
  }
  return {view, selector, choose}
}

describe('有未保存修改时按原目标身份切换', () => {
  beforeEach(() => { vi.resetAllMocks() })

  it.each(['继续编辑','放弃修改','保存'])('%s 与编号复用', async decision => {
    const {view, selector, choose} = await setup()
    await choose('2', decision)
    if (decision === '继续编辑') {
      expect((selector.element as HTMLSelectElement).value).toBe('1')
      expect((view.get('.expectation textarea').element as HTMLTextAreaElement).value).toBe(note)
      expect(api.list).toHaveBeenCalledTimes(1)
    } else {
      expect((selector.element as HTMLSelectElement).value).toBe('3')
      expect(api.list).toHaveBeenLastCalledWith('3','new')
      expect(replace).toHaveBeenLastCalledWith({query: expect.objectContaining({name:'register',fn:'3',version:'new'})})
      expect(view.get('header .actions button').attributes('disabled')).toBeUndefined()
    }
    expect(api.save).toHaveBeenCalledTimes(decision === '保存' ? 1 : 0)
    if (decision === '保存') expect(api.save).toHaveBeenCalledWith(loginRow, expect.objectContaining({expected:note}), false,false)
    expect(api.list).not.toHaveBeenCalledWith('2','new')
    view.unmount()
  })

  it('原场景保存失败仍可编辑并重试', async () => {
    api.save.mockRejectedValueOnce(new Error('修订冲突'))
    const {view, selector, choose} = await setup()
    await choose('2','保存')
    expect((selector.element as HTMLSelectElement).value).toBe(login.id)
    expect(view.get('[role=status]').text()).toContain('修订冲突')
    expect((view.get('.expectation textarea').element as HTMLTextAreaElement).value).toBe(note)
    expect(api.list).toHaveBeenCalledTimes(1)
    await choose('2','保存')
    expect(api.save).toHaveBeenCalledTimes(2)
    expect((selector.element as HTMLSelectElement).value).toBe('3')
    view.unmount()
  })

  it('编号未复用时仍按新版身份进入原目标', async () => {
    const {view, selector, choose} = await setup(undefined,[fn('2','register','new')])
    await choose('2','保存')
    expect((selector.element as HTMLSelectElement).value).toBe('2')
    expect(api.list).toHaveBeenLastCalledWith('2','new')
    expect(api.save).toHaveBeenCalledTimes(1)
    view.unmount()
  })

  it.each(['删除','歧义','再次变版'])('目标%s：提示原稿已保存并阻止误操作', async reason => {
    const list = reason === '删除' ? revised.slice(0,2) : [...revised]
    if (reason === '歧义') list.push(fn('4','register','new'))
    const {view, selector, choose} = await setup(undefined,list)
    if (reason === '再次变版') api.list.mockRejectedValue(conflict())
    await choose('2','保存')
    expect(view.get('[role=status]').text()).toContain('草稿已保存')
    expect(view.get('[role=status]').text()).toContain('重新选择')
    expect((selector.element as HTMLSelectElement).value).toBe('')
    expect(view.find('article').exists()).toBe(false)
    for (const b of view.findAll('header .actions button')) expect(b.attributes('disabled')).toBeDefined()
    expect(api.save).toHaveBeenCalledTimes(1)
    expect(api.generate).not.toHaveBeenCalled()
    view.unmount()
  })

  it('同名 getter 与 setter 按访问器区分', async () => {
    const old = [login,fn('2','A.status','old','setter'),fn('3','A.status','old','getter')]
    const next = [fn('2','A.status','new','getter'),fn('3','A.status','new','setter')]
    const {view, choose} = await setup(old,next)
    await choose('2','保存')
    expect(replace).toHaveBeenLastCalledWith({query:expect.objectContaining({fn:'3',accessor:'setter'})})
    expect(api.list).not.toHaveBeenCalledWith('2','new')
    view.unmount()
  })

  it('保存或读取尚未完成时后发切换不能替换原目标', async () => {
    const {view, selector, choose} = await setup()
    let saved!: () => void
    api.save.mockReturnValueOnce(new Promise<void>(done => {saved=done}))
    await choose('2','保存')
    expect(selector.attributes('disabled')).toBeDefined()
    await selector.setValue('3')
    expect(api.list).toHaveBeenCalledTimes(1)
    let loaded!: (result: ReturnType<typeof response>) => void
    api.list.mockRejectedValueOnce(conflict()).mockReturnValueOnce(new Promise(done => {loaded=done}))
    saved()
    await flushPromises()
    await selector.setValue('2')
    loaded(response(revised[2]))
    await flushPromises()
    expect(api.list.mock.calls).toEqual([['1','old'],['2','old'],['3','new']])
    expect(api.save).toHaveBeenCalledTimes(1)
    expect(replace).toHaveBeenLastCalledWith({query:expect.objectContaining({name:'register',fn:'3'})})
    view.unmount()
  })
})
