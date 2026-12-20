
import { afterEach, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createMemoryHistory, createRouter } from 'vue-router'
import TaskCenterView from './TaskCenterView.vue'
import type { TaskItem } from '@/types'

const api = vi.hoisted(() => ({ fetchTasksApi: vi.fn(), fetchTaskDetailApi: vi.fn(), retryTaskApi: vi.fn() }))
vi.mock('@/api/task', () => api)

function record(id: number, diagramId: number): TaskItem {
  return {
    id, diagramId, projectId: 3, taskType: 'diagram', status: 'success', stage: 'finished',
    message: '生成成功', progress: 100, createdAt: '', finishedAt: null, retryOf: null,
    canRetry: false, retryReason: '只有失败任务可以重试',
    resultJson: {
      code_version: 'upload:1:v3:demo',
      analysis_scope: { kind: 'function', paths: ['src/demo.py'],
        function: { name: 'main', qualified_name: 'Runner.main', path: 'src/demo.py' } },
    },
  }
}

const mounted: Array<{ unmount: () => void }> = []
afterEach(() => {
  mounted.splice(0).forEach((wrapper) => wrapper.unmount())
  vi.resetAllMocks()
})

it('loads an older task by ID and discards stale list and detail responses after navigation', async () => {
  let oldList!: (value: unknown) => void
  let oldDetail!: (value: unknown) => void
  api.fetchTasksApi
    .mockReturnValueOnce(new Promise((resolve) => { oldList = resolve }))
    .mockResolvedValue({ list: [record(1, 11)], total: 55 })
  api.fetchTaskDetailApi
    .mockReturnValueOnce(new Promise((resolve) => { oldDetail = resolve }))
    .mockResolvedValue(record(1, 11))
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/tasks', component: TaskCenterView },
    { path: '/projects', component: { template: '<div />' } },
    { path: '/workspace/:projectId', component: { template: '<div />' } },
  ] })
  await router.push('/tasks?taskId=55')
  const wrapper = mount(TaskCenterView, { global: { plugins: [router] } })
  mounted.push(wrapper)
  await flushPromises()
  await router.push('/tasks?page=2&taskId=1')
  await flushPromises()
  oldList({ list: [record(55, 22)], total: 55 })
  oldDetail(record(55, 22))
  await flushPromises()
  expect(api.fetchTasksApi).toHaveBeenLastCalledWith({ page: 2, pageSize: 50 })
  expect(wrapper.get('.task-item').text()).toContain('#1')
  expect(wrapper.get('.task-detail').text()).toContain('Runner.main')
  expect(wrapper.get('.task-detail').text()).toContain('src/demo.py')
  expect(wrapper.get('.task-detail').text()).toContain('upload:1:v3:demo')
  expect(wrapper.get('[href="/workspace/3?diagramId=11"]').text()).toContain('#11')
  expect(wrapper.find('[href="/workspace/3?diagramId=22"]').exists()).toBe(false)
})

it('shows timeout finalization with the real parse stage and keeps retry unavailable', async () => {
  const task: TaskItem = {
    ...record(5, 0), diagramId: null, taskType: 'parse', status: 'running', stage: 'parsing',
    progress: 10, timeoutPending: true, retryReason: null, message: '任务已到执行时限，正在等待回滚或收尾。',
  }
  api.fetchTaskDetailApi.mockResolvedValue(task)
  api.fetchTasksApi.mockResolvedValue({ list: [task], total: 1 })
  const router = createRouter({ history: createMemoryHistory(), routes: [
    { path: '/tasks', component: TaskCenterView },
    { path: '/projects', component: { template: '<div />' } },
  ] })
  await router.push('/tasks?taskId=5')
  const wrapper = mount(TaskCenterView, { global: { plugins: [router] } })
  mounted.push(wrapper)
  await flushPromises()
  expect(wrapper.get('.task-detail').text()).toContain('超时收尾中')
  expect(wrapper.get('.task-detail').text()).toContain('解析中')
  expect(wrapper.get('.task-detail').text()).toContain('正在等待回滚或收尾')
  expect(wrapper.findAll('button').some((button) => button.text() === '重试')).toBe(false)
})
