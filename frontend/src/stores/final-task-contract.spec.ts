import { beforeEach, describe, expect, it, vi } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'
import { useTaskStore } from './taskStore'
const api = vi.hoisted(() => ({ fetchTaskApi: vi.fn() }))
vi.mock('@/api/project', () => api)
vi.mock('@/utils/config', () => ({ ENABLE_MOCK: false }))

describe('C19: connection and request lifetime', () => {
  beforeEach(() => { setActivePinia(createPinia()); vi.clearAllMocks() })
  it.each(['reset', 'disconnect', 'switch'])('discards a late snapshot after %s', async (change) => {
    let resolve!: (value: unknown) => void
    api.fetchTaskApi.mockReturnValue(new Promise((done) => { resolve = done }))
    const store = useTaskStore()
    store.connect('1')
    const pending = store.loadTask('1', 7, 'sync')
    if (change === 'reset') store.reset()
    else if (change === 'disconnect') store.disconnect()
    else store.connect('2')
    resolve({ id: 7, project_id: 1, status: 'success', progress: 100, message: 'old' })
    await pending
    expect(store.currentTask).toBeNull()
    expect(store.taskHistory).toEqual([])
  })
  it('clears a failed snapshot only after visible progress resumes', async () => {
    const store = useTaskStore()
    store.connect('1')
    expect(store.socketStatus).toBe('idle')
    api.fetchTaskApi.mockRejectedValueOnce(new Error('offline'))
    await store.loadTask('1', 7, 'sync')
    expect(store.socketStatus).toBe('error')
    store.record('1', 6, 'diagram', 'success', 100, 'history', [], false)
    expect(store.socketStatus).toBe('error')
    api.fetchTaskApi.mockResolvedValueOnce({ id: 7, project_id: 1, status: 'success', progress: 100 })
    await store.loadTask('1', 7, 'sync')
    expect(store.socketStatus).toBe('idle')
    expect(store.currentTask?.status).toBe('success')
  })

  it('ignores a late failure after switching', async () => {
    let reject!: (error: unknown) => void
    api.fetchTaskApi.mockReturnValue(new Promise((_, fail) => { reject = fail }))
    const store = useTaskStore()
    store.connect('1')
    const pending = store.loadTask('1', 7, 'sync')
    store.connect('2')
    const before = store.socketStatus
    reject(new Error('old'))
    await pending
    expect(store.socketStatus).toBe(before)
  })
  it('keeps the visible request when a history-only snapshot starts later', async () => {
    let finish!: (value: unknown) => void
    api.fetchTaskApi
      .mockReturnValueOnce(new Promise((resolve) => { finish = resolve }))
      .mockResolvedValueOnce({ id: 7, project_id: 1, status: 'failed', progress: 100, message: 'old diagram' })
    const store = useTaskStore()
    store.connect('1')
    const current = store.loadTask('1', 8, 'sync')
    await store.loadTask('1', 7, 'diagram', () => false)
    finish({ id: 8, project_id: 1, status: 'success', progress: 100, message: 'current sync' })
    await current

    expect(store.currentTask?.taskId).toBe('8')
    expect(store.taskHistory.find((item) => item.taskId === '7')?.message).toBe('old diagram')
  })
  it('only the latest requested task can fill the current panel', async () => {
    let resolve!: (value: unknown) => void
    api.fetchTaskApi.mockReturnValueOnce(new Promise((done) => { resolve = done })).mockResolvedValueOnce({ id: 8, project_id: 1, status: 'success', progress: 100, message: 'latest' })
    const store = useTaskStore()
    store.connect('1')
    const old = store.loadTask('1', 7, 'parse')
    await store.loadTask('1', 8, 'sync')
    resolve({ id: 7, project_id: 1, status: 'failed', progress: 100, message: 'old' })
    await old
    expect(store.currentTask?.taskId).toBe('8')
  })


  it.each(['success', 'failed'])('a late same-task snapshot cannot undo a %s poll', async status => {
    const store = useTaskStore()
    store.connect('1')
    store.record('1', 81, 'diagram', 'running', 35, '进行中')
    let finish!: (value: unknown) => void
    api.fetchTaskApi.mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
    const waiting = store.loadTask('1', 81, 'diagram')
    store.record('1', 81, 'diagram', status, 100, '已结束')
    finish({ id: 81, project_id: 1, status: 'pending', progress: 0, message: '过期响应' })
    await waiting
    expect(store.currentTask?.message).toBe('已结束')
    expect(store.taskHistory[0]?.message).toBe('已结束')
    expect(store.currentTask?.progress).toBe(100)
  })

  it('keeps later progress, accepts final diagnostics and clears the panel when switching projects', async () => {
    const store = useTaskStore()
    store.connect('1')
    store.record('1', 81, 'parse', 'running', 55, '已解析')
    store.record('1', 81, 'parse', 'running', 10, '刚开始')
    expect(store.currentTask?.progress).toBe(55)
    store.record('1', 81, 'parse', 'success', 100, '完成')
    api.fetchTaskApi.mockResolvedValueOnce({ id: 81, project_id: 1, status: 'success', progress: 100, message: '详细信息' })
    await store.loadTask('1', 81, 'parse')
    expect(store.currentTask?.message).toBe('详细信息')
    store.connect('2')
    expect(store.currentTask).toBeNull()
    expect(store.taskHistory).toEqual([])
  })
})
