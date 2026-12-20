import { describe, expect, it } from 'vitest'
import type { Scenario } from '@/api/scenarios'
import pasteCases from '../../../docs/Issue12_联调第三次返修复验/review-cases.json'
import matrix from '../../../docs/Issue12_联调二次返修复验/review-cases.json'
import { exportRows, needsRule } from './scenarioExport'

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
    rule: 'TEST-LIMIT-02',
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
  it.each(pasteCases)('展示字段引用 %s / %s / %s', (suggestion, expected, rule, decision) => {
    expect(needsRule({ ...sample.source, suggestion, behavior: "return 'OK'" },
      { ...sample.fields, expected, rule })).toBe(decision === 'blocked')
  })
  it.each(matrix as [string, string, string, boolean][])('复核 %s / %s / %s', (suggestion, expected, rule, blocked) => {
    expect(needsRule({ ...sample.source, suggestion, behavior: "return 'OK'" },
      { ...sample.fields, expected, rule })).toBe(blocked)
  })
  it.each(['', '待确认', '***', '规则说明：拒绝', '【拒绝】', '已人工核对'])('无独立依据时重新核对历史确认 %s', rule => {
    const row = { ...sample, fields: { ...sample.fields, expected: '**拒\u200b绝**', rule } }
    expect(exportRows([row], 'confirmed', [])).toEqual([])
    expect(exportRows([row], 'selected', [1])[0].status).toBe('待确认')
  })
  it('默认跳过已过期和删除的记录，支持仅导出已确认', () => {
    expect(exportRows(rows, 'all', []).map((row) => row.status)).toEqual(['已确认', '待确认'])
    expect(exportRows(rows, 'confirmed', []).map((row) => row.status)).toEqual(['已确认'])
  })
  it.each(['暂无有效业务预期建议，请人工补充。', '待确认', '无法提供业务预期建议', '无法提供该场景的业务预期建议，因为缺少订购规则文档。'])(
    '拦截没有业务结论的历史确认 %s', expected => {
      expect(exportRows([{...sample, fields: {...sample.fields, expected}}], 'confirmed', [])).toEqual([])
      expect(exportRows([{...sample, fields: {...sample.fields, expected: '无库存时不允许下单'}}], 'confirmed', [])).toHaveLength(1)
    })
  it.each(['（待确认）', '**待确认**', '---', '待人工复核', '【待确认】', '“待\u200b确\u3000认”', '  '])(
    '三种导出范围都使用相同的确认判定 %s', expected => {
      const item = {...sample, fields: {...sample.fields, expected}}
      expect(exportRows([item], 'confirmed', [])).toHaveLength(0)
      for (const range of ['all', 'selected']) {
        expect(exportRows([item], range, [item.id])).toMatchObject([{expected, status: '待确认'}])
      }
    })
  it('导出前排除带有矛盾或占位预期的历史确认', () => {
    for (const row of [{ ...sample, warning: '前置判断缺失' },
      { ...sample, fields: { ...sample.fields, expected: '缺乏业务预期建议' } }]) {
      expect(exportRows([row], 'confirmed', [])).toEqual([])
      expect(exportRows([row], 'all', [])[0].status).toBe('待确认')
    }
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
  it('生成器不会以普通调用的隐式返回导出', () => {
    const src = {...sample.source, generator_kind:'生成器', implicit:true, call_behavior:'调用得到生成器对象'}
    const row = {...sample, source:src, warning:'生成器语义暂不支持，待人工分析'}
    const [item] = exportRows([row], 'all', [])
    expect(item.behavior).toBe(src.call_behavior)
    expect(item.function_end).toBeUndefined()
    expect(exportRows([row], 'confirmed', [])).toHaveLength(0)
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
