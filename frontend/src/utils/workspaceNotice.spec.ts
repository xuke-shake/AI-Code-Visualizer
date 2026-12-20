import { expect, it } from 'vitest'
import { projectNotice } from './workspaceNotice'

it('保留项目加载状态和结构降级说明', () => {
  expect(projectNotice('')).toBe('项目加载完成')
  expect(projectNotice('结构降级视图')).toBe('项目加载完成 · 结构降级视图')
})
