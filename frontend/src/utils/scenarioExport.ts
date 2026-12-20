import { editableFields, modeLabels, type Scenario } from '@/api/scenarios'
import { downloadText } from './download'

import policy from '../../../backend/app/agents/expectation_policy.json'

const placeholder = new RegExp('^(?:' + policy.placeholders.join('|') + ')$', 'i')
const refusal = new RegExp('^(?:' + policy.refusals.join('|') + ')$', 'i')
const outcomeTokens = new RegExp(policy.review_literal + '|' + policy.separators, 'gu')
const emptyOutcome = new RegExp('^(?:' + policy.empty_outcome.join('|') + ')$', 'u')
export const reviewDeclaration = policy.review_declaration

function unwrap(value: string) {
  let text = value.trim()
  while (text) {
    const pair = policy.wrappers.find(([left, right]) => text.length >= left.length + right.length &&
      text.startsWith(left) && text.endsWith(right))
    if (!pair) break
    text = text.slice(pair[0].length, -pair[1].length).trim()
  }
  return text
}

export function validExpectation(value: string) {
  const pending = [value.normalize('NFKC').replace(/\p{Cf}/gu, '')]
  let substantive = false
  while (pending.length) {
    const part = unwrap(pending.pop()!.trim().replace(/^(?:[>#]+|[-+*](?=\s))\s*/u, ''))
    if (placeholder.test(part)) continue
    let offset = 0
    for (const token of part.matchAll(outcomeTokens)) {
      if (token[1]) continue
      pending.push(part.slice(offset, token.index))
      offset = (token.index ?? 0) + token[0].length
    }
    if (offset) {
      pending.push(part.slice(offset))
      continue
    }
    const compact = part.replace(/[\s\p{Cf}]/gu, '').replace(/^[*_~`]+|[*_~`]+$/gu, '')
    if (refusal.test(part) || refusal.test(compact)) return false
    if (/[\p{L}\p{N}]/u.test(compact) && !outcomeLabels.has(compact) && compact !== reviewDeclaration &&
        !emptyOutcome.test(compact) && !missingRule.test(compact) && !placeholder.test(part) && !placeholder.test(compact))
      substantive = true
  }
  return substantive
}

export const fieldLabels = policy.field_labels
const labels = [...Object.values(fieldLabels).map(label => label.replace(/\s/gu, '')), ...policy.review_labels]
const outcomeLabels = new Set(labels)
const reviewLabel = new RegExp('^(?:' + labels.map(label => label.replace(/[.*+?^$\x7b\x7d()|[\]\\]/g, '\\$&')).join('|') + ')[:：]', 'iu')
const reviewWrappers = policy.wrappers.filter(([left]) => !policy.quote_pairs.some(([quote]) => quote === left))
const rulePlaceholders = new Set(policy.review_placeholders.map(text => text.toLowerCase()))

const literal = new RegExp(policy.review_literal, 'gu')
const wholeLiteral = new RegExp('^(?:' + policy.review_literal + ')$', 'u')
const layout = new RegExp(policy.review_layout, 'gu')
const missingRule = new RegExp('^(?:' + policy.missing_rule + ')$', 'iu')

function reviewText(value: string) {
  let text = value.split(literal).map((part, index) => index % 2 ? part :
    part.normalize('NFKC').replace(/[\s\p{Cf}]/gu, '').replace(layout, '')).join('')
  while (text) {
    let left = 0
    let right = text.length
    while (left < right && policy.review_decoration.includes(text[left])) left++
    while (right > left && policy.review_decoration.includes(text[right - 1])) right--
    let stripped = text.slice(left, right).replace(reviewLabel, '')
    const pair = reviewWrappers.find(([a, b]) => stripped.length >= a.length + b.length &&
      stripped.startsWith(a) && stripped.endsWith(b))
    if (pair) stripped = stripped.slice(pair[0].length, -pair[1].length)
    if (stripped === text) break
    text = stripped
  }
  return text
}

function quotedBody(text: string): string | undefined {
  if (wholeLiteral.test(text)) return text.slice(1, -1)
  for (const [left, right] of policy.quote_pairs) {
    if (left === right || !text.startsWith(left) || !text.endsWith(right)) continue
    let depth = 0
    for (let i = 0; i < text.length; i++) {
      if (text[i] === left) depth++
      if (text[i] === right) depth--
      if (depth === 0) {
        if (i === text.length - 1) return text.slice(1, -1)
        break
      }
    }
  }
}

function* quotedForms(text: string) {
  yield text
  let body = quotedBody(text)
  while (body !== undefined) {
    text = reviewText(body)
    yield text
    body = quotedBody(text)
  }
}

function sameReview(left: string, right: string) {
  for (const form of quotedForms(left)) if (form === right) return true
  for (const form of quotedForms(right)) if (form === left) return true
  return false
}

export function usesSuggestion(source: Scenario['source'], expected: string) {
  return (source.mode === 'ai' || source.mode === 'assisted') && !!reviewText(source.suggestion || '') &&
    sameReview(reviewText(source.suggestion), reviewText(expected))
}

export function needsRule(source: Scenario['source'], fields: Scenario['fields']) {
  if (!usesSuggestion(source, fields.expected)) return false
  const rule = reviewText(fields.rule)
  for (const form of quotedForms(rule)) {
    if (!validExpectation(form) || missingRule.test(form) || rulePlaceholders.has(form.toLowerCase())) return true
  }
  return !validExpectation(fields.rule) || sameReview(rule, reviewText(source.suggestion)) || sameReview(rule, reviewText(source.behavior))
}

export function statusOf(item: Scenario) {
  if (item.stale) return '已过期'
  return item.confirmed && !item.source.decorator_warning && !item.warning && !needsRule(item.source, item.fields) && validExpectation(item.fields.expected) ? '已确认' : '待确认'
}

export function exportRows(items: Scenario[], range: string, picked: number[]) {
  return items
    .filter((item) => {
      if (item.deleted) return false
      if (range === 'selected') return picked.includes(item.id)
      return !item.stale && (range === 'all' || statusOf(item) === '已确认')
    })
    .map((item) => {
      const fields = editableFields(item)
      const { source } = item
      const evidence = source.code
        .split('\n')
        .slice(fields.start - source.start, fields.end - source.start + 1)
        .join('\n')
      return {
        ...fields,
        status: statusOf(item),
        warning: item.warning || undefined,
        review_warning: item.review_warning || undefined,
        previously_confirmed: item.previously_confirmed || undefined,
        previous_review: source.previous_review,
        body_record: source.body_record,
        decorators: source.decorators,
        owner_decorators: source.owner_decorators,
        file: source.file,
        function: source.name,
        version: source.version,
        origin: source.mode,
        behavior: source.call_behavior || source.behavior,
        suggestion: source.suggestion,
        suggestion_status: source.suggestion_status,
        steps: source.steps,
        function_end: source.implicit && !source.generator_kind ? source.end : undefined,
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
      ...(row.review_warning ? ['人工复核：' + row.review_warning] : []),
      ...(row.previously_confirmed ? ['历史确认：曾确认，现需复核'] : []),
      ...(row.previous_review ? ['复核前记录：' + JSON.stringify(row.previous_review)] : []),
      ...(['ai', 'assisted'].includes(row.origin) ? [fieldLabels.suggestion + '：' + row.suggestion] : []),
      '触发条件：' + row.condition,
      '输入：' + row.inputs,
      fieldLabels.behavior + '：' + row.behavior,
      fieldLabels.expected + '：' + row.expected,
      fieldLabels.rule + '：' + row.rule,
      ...(row.owner_decorators ? [
        '类装饰器依据：' + row.owner_decorators.file + ' / ' + row.owner_decorators.name +
          ' 第 ' + row.owner_decorators.start + '–' + row.owner_decorators.end + ' 行',
        row.owner_decorators.text,
      ] : []),
      ...(row.decorators ? ['装饰器依据：第 ' + row.decorators.start + '–' + row.decorators.end + ' 行', row.decorators.text] : []),
      ...(row.body_record ? ['历史函数体记录：' + JSON.stringify(row.body_record)] : []),
      ...row.steps.map((s) => '第 ' + s.line + (s.end_line ? '–' + s.end_line : '') + ' 行 ' + s.test + (s.taken ? ' 成立' : ' 不成立')),
      ...(row.function_end ? ['函数在第 ' + row.function_end + ' 行自然结束，未执行显式返回。'] : []),
      '源码依据：第 ' + row.start + '–' + row.end + ' 行',
      row.evidence,
    ]
    if (row.defect) details.push('缺陷：' + row.defect.description + ' · ' + row.defect.status)
    lines.push(details.join('\n').replace(/^/gm, '    '), '')
  }
  downloadText(lines.join('\n'), 'scenarios.md', 'text/markdown')
}
