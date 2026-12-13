import { modeLabels, type Scenario } from '@/api/scenarios'
import { downloadText } from './download'

export function statusOf(item: Scenario) {
  if (item.stale) return '已过期'
  return item.confirmed ? '已确认' : '待确认'
}

export function exportRows(items: Scenario[], range: string, picked: number[]) {
  return items
    .filter((item) => {
      if (item.deleted) return false
      if (range === 'selected') return picked.includes(item.id)
      return !item.stale && (range === 'all' || item.confirmed)
    })
    .map((item) => {
      const { fields, source } = item
      const evidence = source.code
        .split('\n')
        .slice(fields.start - source.start, fields.end - source.start + 1)
        .join('\n')
      return {
        ...fields,
        status: statusOf(item),
        warning: item.warning || undefined,
        file: source.file,
        function: source.name,
        version: source.version,
        origin: source.mode,
        behavior: source.behavior,
        suggestion: source.suggestion,
        steps: source.steps,
        evidence,
        defect: item.defect,
      }
    })
}

export function downloadScenarios(rows: ReturnType<typeof exportRows>, format: string) {
  if (format === 'json') {
    downloadText(JSON.stringify(rows, null, 2), 'scenarios.json', 'application/json')
    return
  }
  const lines = ['# 测试场景', '']
  // Indented blocks keep arbitrary source and user text literal in Markdown.
  for (const [i, row] of rows.entries()) {
    lines.push('## 场景 ' + (i + 1) + ' · ' + row.status, '')
    const details = [
      '名称：' + row.title,
      '函数：' + row.file + ' / ' + row.function,
      '源码版本：' + row.version,
      '生成方式：' + modeLabels[row.origin],
      ...(row.warning ? ['核对提示：' + row.warning] : []),
      '触发条件：' + row.condition,
      '输入：' + row.inputs,
      '当前行为：' + row.behavior,
      '业务预期：' + row.expected,
      '规则说明：' + row.rule,
      ...row.steps.map((s) => '第 ' + s.line + ' 行 ' + s.test + (s.taken ? ' 成立' : ' 不成立')),
      '源码依据：第 ' + row.start + '–' + row.end + ' 行',
      row.evidence,
    ]
    if (row.defect) details.push('缺陷：' + row.defect.description + ' · ' + row.defect.status)
    lines.push(details.join('\n').replace(/^/gm, '    '), '')
  }
  downloadText(lines.join('\n'), 'scenarios.md', 'text/markdown')
}
