import { expect, it } from 'vitest'
import type { Scenario } from '@/api/scenarios'
import { exportRows, needsRule, statusOf } from './scenarioExport'

const original = '用户未找到账户，但密码匹配正确。'
const full = 'AI 原建议：' + original
const cases: [string, string, string, boolean][] = [
  ['原内容复写', original, original, true],
  ['引用原建议', '“' + original + '”', '', true],
  ['整行粘到规则', original, full, true],
  ['整行粘到预期', full, '', true],
  ['引号包裹占位语', original, '“暂无业务规则”', true],
  ['人工修订', '账号存在且密码匹配时允许登录。', '', false],
]
for (const mode of ['ai', 'assisted'] as const) {
  it.each(cases)(mode + ' 历史确认重新评估 %s', (_, expected, rule, blocked) => {
    const item: Scenario = {
      id: 12, revision: 2, confirmed: true, stale: false, deleted: false, defect: null,
      fields: { title: '登录成功', inputs: '{}', condition: '直接进入函数', start: 1, end: 1, expected, rule },
      source: { mode, suggestion: original, behavior: "return 'OK'", name: 'login', file: 'login.py',
        start: 1, end: 1, line: 1, end_line: 1, code: "def login(): return 'OK'", version: 'example', steps: [] },
    }
    const label = blocked ? '待确认' : '已确认'
    expect.soft(needsRule(item.source, item.fields)).toBe(blocked)
    expect.soft(statusOf(item)).toBe(label)
    expect.soft(exportRows([item], 'confirmed', [])).toHaveLength(blocked ? 0 : 1)
    expect.soft(exportRows([item], 'selected', [12])[0].status).toBe(label)
  })
}
