import { mermaidNodeLabel, mermaidObjectId } from './diagramClick'

export interface FlowStep {
  id: string
  label: string
}

export interface HighlightStepTarget {
  id: string
  label?: string
  certain?: boolean
  structureFrom?: string[]
  callsFrom?: string[]
}

export interface FlowHighlightResult {
  matchedIds: string[]
  unmatched: string[]
  ignoredUncertain: string[]
}

function flowNodes(svg: SVGElement): Map<string, Element> {
  const nodes = new Map<string, Element>()
  const ambiguous = new Set<string>()
  for (const node of svg.querySelectorAll('g.node')) {
    const id = mermaidObjectId(node, 'flowchart')
    if (!id || ambiguous.has(id)) continue
    if (nodes.has(id)) {
      ambiguous.add(id)
      nodes.delete(id)
    } else {
      nodes.set(id, node)
    }
  }
  return nodes
}

export function getFlowSteps(svg: SVGElement): FlowStep[] {
  return Array.from(flowNodes(svg), ([id, node]) => ({ id, label: mermaidNodeLabel(node) || id }))
}

export function clearFlowchartHighlight(svg: SVGElement | null): void {
  svg?.querySelectorAll('.step-highlighted').forEach((el) => el.classList.remove('step-highlighted'))
  svg?.querySelectorAll('.step-highlight-edge').forEach((el) => el.classList.remove('step-highlight-edge'))
}

export function applyFlowchartHighlight(
  svg: SVGElement | null,
  targets: HighlightStepTarget[] = [],
  diagramType?: string,
): FlowHighlightResult {
  clearFlowchartHighlight(svg)
  const result: FlowHighlightResult = { matchedIds: [], unmatched: [], ignoredUncertain: [] }
  if (!svg || !targets.length || (diagramType && diagramType !== 'flowchart')) return result

  const nodes = flowNodes(svg)
  const matched = new Set<string>()
  for (const target of targets) {
    const display = target.label || target.id
    const node = nodes.get(target.id)
    if (target.certain !== true) {
      result.ignoredUncertain.push(display)
    } else if (!node) {
      result.unmatched.push(display)
    } else {
      node.classList.add('step-highlighted')
      matched.add(target.id)
    }
  }
  result.matchedIds = [...matched]

  const paths = Array.from(svg.querySelectorAll('path.flowchart-link[data-edge="true"][data-id]'))
  for (const target of targets) {
    if (!matched.has(target.id)) continue
    for (const start of [...(target.structureFrom ?? []), ...(target.callsFrom ?? [])]) {
      if (!matched.has(start)) continue
      // Only directed containment and calls retained by server-side evidence checks.
      const id = 'L_' + start + '_' + target.id + '_0'
      const candidates = paths.filter((path) => path.getAttribute('data-id') === id)
      if (candidates.length === 1) candidates[0].classList.add('step-highlight-edge')
    }
  }
  return result
}

