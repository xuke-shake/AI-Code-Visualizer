import type { FunctionItem } from '@/types'
import type { LocationQuery } from 'vue-router'

// 旧索引可能没有可识别的后缀。仅排除已知的非 Python 源码。
export function supportsTestScenarios(filePath?: string): boolean {
  return !/\.(?:vue|[cm]?[jt]sx?|java|go)$/i.test(filePath ?? '')
}

export function functionQuery(fn: FunctionItem, project: string) {
  return { project, fn: fn.id, file: fn.filePath, name: fn.name, line: String(fn.startLine),
    version: fn.version || '', accessor: fn.accessor || '', hash: fn.hash || '' }
}

// IDs and line numbers identify a definition only inside the same index version.
export function locateFunction(list: FunctionItem[], old: FunctionItem) {
  if (!old.version || !old.hash || !old.filePath || !old.name) return undefined
  const candidates = list.filter(fn => fn.name === old.name && fn.filePath === old.filePath &&
    (fn.accessor || '') === (old.accessor || ''))
  if (list.some(fn => fn.version === old.version)) {
    return candidates.find(fn => fn.version === old.version && fn.id === old.id && fn.hash === old.hash &&
      (!old.startLine || fn.startLine === old.startLine))
  }
  const exact = candidates.filter(fn => fn.hash === old.hash)
  return exact.length === 1 ? exact[0] : candidates.length === 1 ? candidates[0] : undefined
}

export function entryFunction(list: FunctionItem[], query: LocationQuery, project: string) {
  if (query.reselect || (query.project && query.project !== project)) return undefined
  if (!('fn' in query)) return list[0]
  if (![query.fn, query.file, query.name, query.version, query.hash].every(v => typeof v === 'string' && v)) return undefined
  return locateFunction(list, { id: String(query.fn), name: String(query.name), filePath: String(query.file),
    version: String(query.version), hash: String(query.hash), accessor: String(query.accessor || ''),
    startLine: Number(query.line || 0) })
}
