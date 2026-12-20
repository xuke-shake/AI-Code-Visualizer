import type { CallSite, DiagramNodeSource } from '@/types'

// The server supplies the exact AST callee followed by (). Match it verbatim
// inside balanced grouping, without rewriting the callee or its arguments.
function matchesCallee(text: string, evidence: string): boolean {
  if (evidence === text) return true
  if (typeof evidence !== 'string' || !evidence.endsWith('()') || !text.endsWith(')')) return false
  const callee = evidence.slice(0, -2)
  if (!callee || callee.trim() !== callee || callee.endsWith(')')) return false
  const trivia = /(?:[ \t\f\n]|\\\n|#[^\n]*\n)*/y
  function skip(offset: number): number {
    trivia.lastIndex = offset
    trivia.exec(text)
    return trivia.lastIndex
  }
  let pos = 0
  let wrappers = 0
  while (!text.startsWith(callee, pos)) {
    if (text[pos] !== '(') return false
    wrappers++
    pos = skip(pos + 1)
  }
  pos = skip(pos + callee.length)
  while (wrappers > 0) {
    if (text[pos] !== ')') return false
    wrappers--
    pos = skip(pos + 1)
  }
  return text[pos] === '('
}

function matches(node: DiagramNodeSource, site: CallSite): boolean {
  if (!site || site.status !== 'resolved' || site.version !== node.fileHash || !site.source
    || !site.evidence || !site.caller || !node.startLine || !node.endLine
    || site.start_line < node.startLine || site.end_line > node.endLine
    || site.start_line > site.end_line || site.start_col < 0 || site.end_col < 0
    || ![site.start_line, site.end_line, site.start_col, site.end_col].every(Number.isInteger)) return false
  const bytes = new TextEncoder()
  // Python AST columns are UTF-8 byte offsets, not JS string indices.
  const lines = node.code.split('\n').slice(site.start_line - node.startLine, site.end_line - node.startLine + 1)
  if (lines.length !== site.end_line - site.start_line + 1) return false
  const last = lines.length - 1
  if (site.start_col >= bytes.encode(lines[0]).length || site.end_col > bytes.encode(lines[last]).length) return false
  const text = lines.map((line, i) => new TextDecoder().decode(
    bytes.encode(line).slice(i === 0 ? site.start_col : 0, i === last ? site.end_col : undefined),
  )).join('\n')
  return text === site.source && matchesCallee(text, site.evidence)
}

export function exportCalls(code: string, sources: Record<string, DiagramNodeSource>, revision?: string | null) {
  const calls: (CallSite & { caller_node: string; target_node: string })[] = []
  if (!revision) return calls
  const edges = new Map<string, number>()
  const labels = new Map<string, string>()
  for (const line of code.split('\n')) {
    if (line.trimStart().startsWith('%%')) continue
    const normalized = line.replace(/([\w-]+)\[(?:"([^"]*)"|([^[\]";]+))\]/g,
      (_, id: string, quoted: string | undefined, plain: string) => {
        const label = quoted ?? plain
        labels.set(id, labels.has(id) && labels.get(id) !== label ? '' : label)
        return id
      })
    const match = normalized.match(/^\s*([\w-]+)\s*-->\s*([\w-]+)\s*;?\s*$/)
    if (match) {
      const key = match[1] + '>' + match[2]
      edges.set(key, (edges.get(key) ?? 0) + 1)
    }
  }
  // The server verifies node labels and edge signatures for this exact snapshot or draft preview.
  const valid = (key: string, item?: DiagramNodeSource) => item && !item.unresolved && item.nodeId === key
    && item.codeVersion === revision && item.fileHash && item.filePath && item.code && item.objectLabel
    && labels.get(key) === item.objectLabel
  for (const [target, node] of Object.entries(sources)) {
    if (!node.callSites || !valid(target, node)) continue
    for (const [start, sites] of Object.entries(node.callSites)) {
      if (!valid(start, sources[start]) || edges.get(start + '>' + target) !== 1 || !Array.isArray(sites)) continue
      for (const site of sites) {
        if (matches(sources[start], site)) calls.push({ ...site, caller_node: start, target_node: target })
      }
    }
  }
  return calls
}
