import { expect, it } from 'vitest'
import type { CallSite, DiagramNodeSource } from '@/types'
import { exportCalls } from './exportCalls'

const graph = 'flowchart TD\na["function: run"]\nb["function: go"]\na --> b'
const width = (s: string) => new TextEncoder().encode(s).length
function fixture(parts: string[], evidence: string[]) {
  let code = 'def run(): return '
  const sites = parts.map((source, i): CallSite => {
    const start = code.split('\n')
    const end = (code + source).split('\n')
    code += source + '+'
    return { source, evidence: evidence[i], start_line: start.length, end_line: end.length,
      start_col: width(start[start.length - 1]), end_col: width(end[end.length - 1]),
      caller: 'run', version: 'file', status: 'resolved' }
  })
  const a: DiagramNodeSource = { nodeId: 'a', filePath: 'a.py', fileHash: 'file', codeVersion: 'rev',
    objectLabel: 'function: run', startLine: 1, endLine: code.split('\n').length, code: code.slice(0, -1) }
  return { a, b: { ...a, nodeId: 'b', objectLabel: 'function: go', callSites: { a: sites } } }
}

it('exports all parenthesized sites on a single edge', () => {
  const nodes = fixture(['go(1)', '(go)(2)', '((go))(3)'], Array(3).fill('go()'))
  expect(exportCalls(graph, nodes, 'rev').map(s => [s.start_col, s.end_col])).toEqual([[18,23],[24,31],[32,41]])
  expect(exportCalls(graph.replace('a --> b','b --> a'), nodes, 'rev')).toEqual([])
  expect(exportCalls(graph, nodes, 'stale')).toEqual([])
  expect(exportCalls(graph, nodes, 'rev')).toHaveLength(3)
})

it('checks nested aliases, multiline comments, Unicode byte columns and repeated calls', () => {
  const src = ['(((first)))(1)', '(中文)(2)', '(first)(1)', '(first)(1)', '(\n (计算) # )\n)(\n  2\n)', '((pkg.go))(1)']
  const nodes = fixture(src, ['first()', '中文()', 'first()', 'first()', '计算()', 'pkg.go()'])
  expect(exportCalls(graph, nodes, 'rev').map(s => s.source)).toEqual(src)
  const sites = nodes.b.callSites.a
  sites[0].evidence = 'second()'
  sites[1].start_col++
  sites[2].version = 'old'
  sites[3].status = 'unknown'
  sites[4].evidence = '()'
  sites[5].evidence = 'go()'
  expect(exportCalls(graph, nodes, 'rev')).toEqual([])
})
