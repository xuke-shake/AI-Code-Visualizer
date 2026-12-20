import { expect, it } from 'vitest'
import type { CallSite, DiagramNodeSource } from '@/types'
import { exportCalls } from './exportCalls'

const code = 'flowchart TD\na["function: run"]\nb["function: go"]\na --> b'
function sample() {
  const line = 'def run(): return first(1)+second(2)+first(1)+中文(\n  3\n)'
  const sites = ['first(1)', 'second(2)', 'first(1)', '中文(\n  3\n)'].map((source, i): CallSite => {
    const start = i === 2 ? line.lastIndexOf(source) : line.indexOf(source)
    return { source, start_line: 1, start_col: start, end_line: i === 3 ? 3 : 1,
      end_col: i === 3 ? 1 : start + source.length, caller: 'run', version: 'file',
      evidence: source.split('(')[0] + '()', status: 'resolved' }
  })
  const a: DiagramNodeSource = { nodeId: 'a', filePath: 'a.py', fileHash: 'file', codeVersion: 'rev',
    objectLabel: 'function: run', startLine: 1, endLine: 3, code: line }
  return { a, b: { ...a, nodeId: 'b', objectLabel: 'function: go', callSites: { a: sites } } }
}

it('keeps aliases, multiplicity and multiline UTF-8 on undo', () => {
  const nodes = sample()
  for (const changed of [code.replace('a --> b', ''), code.replace('a --> b', 'b --> a'),
    code.replace('go', 'other'), code + '\na --> b']) expect(exportCalls(changed, nodes, 'rev')).toEqual([])
  expect(exportCalls(code, nodes, 'rev').map(s => s.evidence)).toEqual(['first()', 'second()', 'first()', '中文()'])
})

it('does not carry old project or file evidence to another revision', () => {
  const nodes = sample()
  expect(exportCalls(code, nodes, 'new')).toEqual([])
  nodes.a.fileHash = 'new file'
  expect(exportCalls(code, nodes, 'rev')).toEqual([])
  expect(exportCalls(code, {}, 'rev')).toEqual([])
})

it('drops wrong byte offsets and swapped aliases independently', () => {
  const nodes = sample()
  nodes.b.callSites.a[0].evidence = 'second()'
  nodes.b.callSites.a[1].start_col++
  expect(exportCalls(code, nodes, 'rev').map(s => s.evidence)).toEqual(['first()', '中文()'])
})
