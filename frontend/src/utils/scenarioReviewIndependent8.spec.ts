import { expect, it } from 'vitest'
import type { Scenario } from '@/api/scenarios'
import { exportRows, statusOf } from './scenarioExport'

const original = '用户未找到账户，但密码匹配正确。'
const cases: [string, string, string, boolean][] = [
  ['没有业务规则', '暂无业务规则', '', true],
  ['仅复述核对声明', '我已根据业务规则核对该场景', '', true],
  ['人工修订', '账号存在且密码匹配时允许登录。', '', false],
]
for (const mode of ['rules', 'ai', 'assisted'] as const) {
  it.each(cases)(mode + ' 历史确认重新评估 %s', (_, expected, rule, blocked) => {
    const item: Scenario = {
      id: 12, revision: 2, confirmed: true, stale: false, deleted: false, defect: null,
      fields: { title: '登录成功', inputs: '{}', condition: '直接进入函数', start: 1, end: 1, expected, rule },
      source: { mode, suggestion: mode === 'rules' ? '' : original, behavior: "return 'OK'", name: 'login', file: 'login.py',
        start: 1, end: 1, line: 1, end_line: 1, code: "def login(): return 'OK'", version: 'example', steps: [] },
    }
    const label = blocked ? '待确认' : '已确认'
    expect.soft(statusOf(item)).toBe(label)
    expect.soft(exportRows([item], 'confirmed', [])).toHaveLength(blocked ? 0 : 1)
    expect.soft(exportRows([item], 'selected', [12])[0].status).toBe(label)
  })
}
