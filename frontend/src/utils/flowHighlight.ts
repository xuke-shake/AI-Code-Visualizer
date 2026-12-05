export interface HighlightStepTarget {
  id: string
  label?: string
  /** false 表示未知或不确定关联，绝不画成确定路径 */
  certain?: boolean
}

export interface FlowHighlightResult {
  matchedIds: string[]
  unmatched: string[]
  ignoredUncertain: string[]
}

function normalizeText(raw: string | null | undefined): string {
  return (raw || '').replace(/\s+/g, ' ').trim()
}

function extractFlowNodeId(node: Element): string {
  const dataId = normalizeText(node.getAttribute('data-id'))
  if (dataId) return dataId
  const rawId = normalizeText(node.getAttribute('id'))
  if (!rawId) return ''
  return rawId.replace(/^.*flowchart-/, '').replace(/-\d+$/, '').trim()
}

/** 清除 SVG 中所有步骤和路径高亮 */
export function clearFlowchartHighlight(svg: SVGElement | null): void {
  if (!svg) return
  svg.querySelectorAll('.step-highlighted').forEach((el) => el.classList.remove('step-highlighted'))
  svg.querySelectorAll('.step-highlight-edge').forEach((el) => el.classList.remove('step-highlight-edge'))
}

/** 仅对流程图中已确认的步骤施加高亮；不确定或未知关联绝不画成确定路径 */
export function applyFlowchartHighlight(
  svg: SVGElement | null,
  targets: HighlightStepTarget[] = [],
  diagramType?: string,
): FlowHighlightResult {
  clearFlowchartHighlight(svg)
  const result: FlowHighlightResult = {
    matchedIds: [],
    unmatched: [],
    ignoredUncertain: [],
  }

  if (!svg || targets.length === 0) return result
  if (diagramType && diagramType !== 'flowchart') return result

  const nodes = Array.from(svg.querySelectorAll('g.node'))
  const byId = new Map<string, Element>()
  const byLabel = new Map<string, Element>()
  const domToNodeId = new Map<Element, string>()

  for (const node of nodes) {
    const nodeId = extractFlowNodeId(node)
    const label = normalizeText(node.querySelector('text')?.textContent || node.textContent)
    if (nodeId) {
      byId.set(nodeId, node)
      domToNodeId.set(node, nodeId)
    }
    if (label && !byLabel.has(label)) {
      byLabel.set(label, node)
    }
  }

  const matchedNodeIds = new Set<string>()
  for (const target of targets) {
    const display = target.label || target.id
    if (target.certain === false) {
      result.ignoredUncertain.push(display)
      continue
    }
    const idKey = normalizeText(target.id)
    const labelKey = normalizeText(target.label)
    let matchedEl =
      (idKey && byId.get(idKey)) ||
      (labelKey && byLabel.get(labelKey)) ||
      (idKey && byLabel.get(idKey)) ||
      null

    if (!matchedEl && idKey) {
      matchedEl =
        nodes.find((node) => (node.getAttribute('id') || '').includes(idKey)) || null
    }

    if (!matchedEl) {
      result.unmatched.push(display)
      continue
    }
    matchedEl.classList.add('step-highlighted')
    const resolvedId = domToNodeId.get(matchedEl) || idKey || labelKey
    if (resolvedId && !matchedNodeIds.has(resolvedId)) {
      matchedNodeIds.add(resolvedId)
      result.matchedIds.push(resolvedId)
    }
  }

  // 只有“没有未知/不确定关联”且边两端都是已确认命中节点时，才高亮该确定路径边
  if (matchedNodeIds.size >= 2 && result.ignoredUncertain.length === 0) {
    const edges = Array.from(svg.querySelectorAll('path.flowchart-link, g.edgePath path, g.edgePaths path'))
    const matchedList = Array.from(matchedNodeIds)
    for (const edge of edges) {
      const edgeId = edge.getAttribute('data-id') || edge.getAttribute('id') || ''
      const edgeBody = edgeId.replace(/^L_/, '').replace(/_\d+$/, '')
      const isMatchedPair = matchedList.some((fromId) =>
        matchedList.some((toId) => fromId !== toId && edgeBody === `${fromId}_${toId}`),
      )
      if (isMatchedPair) {
        edge.classList.add('step-highlight-edge')
        continue
      }
      const cls = edge.getAttribute('class') || ''
      const lsMatch = cls.match(/\bLS-([^\s]+)/)
      const leMatch = cls.match(/\bLE-([^\s]+)/)
      if (lsMatch && leMatch && matchedNodeIds.has(lsMatch[1]) && matchedNodeIds.has(leMatch[2])) {
        edge.classList.add('step-highlight-edge')
      }
    }
  }

  return result
}