import { describe, expect, it } from 'vitest'
import type { Scenario } from '@/api/scenarios'
import { exportRows } from './scenarioExport'

const sample: Scenario = {
  id: 1,
  revision: 1,
  confirmed: true,
  deleted: false,
  stale: false,
  defect: null,
  fields: {
    title: '负数',
    condition: 'x < 0',
    inputs: '-1',
    expected: '拒绝',
    rule: '',
    start: 8,
    end: 9,
  },
  source: {
    file: 'limits.py',
    name: 'check',
    start: 7,
    end: 10,
    line: 9,
    end_line: 9,
    code: 'def check(x):\n    if x < 0:\n        return False\n    return True',
    version: 'old',
    behavior: 'return False',
    suggestion: '拒绝',
    mode: 'ai',
    steps: [{ test: 'x < 0', taken: true, line: 8 }],
  },
}
const rows = [
  sample,
  { ...sample, id: 2, confirmed: false },
  { ...sample, id: 3, stale: true },
  { ...sample, id: 4, deleted: true },
]

describe('场景导出', () => {
  it('默认跳过已过期和删除的记录，支持仅导出已确认', () => {
    expect(exportRows(rows, 'all', []).map((row) => row.status)).toEqual(['已确认', '待确认'])
    expect(exportRows(rows, 'confirmed', []).map((row) => row.status)).toEqual(['已确认'])
  })
  it('手动选中旧记录时保留版本和源文件绝对行号对应的证据', () => {
    const selected = exportRows(rows, 'selected', [3, 4])
    expect(selected).toHaveLength(1)
    expect(selected[0]).toMatchObject({
      status: '已过期',
      version: 'old',
      evidence: '    if x < 0:\n        return False',
    })
  })
  it('导出时保留未知步骤原因，不补造分支', () => {
    const item: Scenario = {
      ...sample,
      warning: '未知步骤：未解析的调用',
      confirmed: false,
      source: { ...sample.source, mode: 'rules', behavior: '未知', steps: [] },
    }
    expect(exportRows([item], 'all', [])[0]).toMatchObject({
      warning: item.warning, status: '待确认', behavior: '未知', steps: [],
    })
    expect(exportRows([item], 'confirmed', [])).toEqual([])
  })
})
