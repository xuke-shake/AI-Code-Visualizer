import type { DiagramNodeSource } from '@/types'

export interface DiagramClickPayload {
  label: string
  nodeId?: string
  candidates: string[]
}

export function diagramLabel(text: string | null | undefined): string {
  return (text || '').replace(/\s+/g, ' ').trim()
}

function objectClick(label: string, nodeId?: string): DiagramClickPayload {
  return { label: label || nodeId || '未知对象', nodeId, candidates: nodeId ? [nodeId] : [] }
}

/** Mermaid scopes SVG IDs with the containing SVG's ID and appends a render ordinal. */
export function mermaidObjectId(node: Element, kind: 'flowchart' | 'state' | 'classId'): string | undefined {
  const svgId = node.closest('svg')?.id
  const renderId = node.id
  const localId = svgId && renderId.startsWith(svgId + '-') ? renderId.slice(svgId.length + 1) : renderId
  if (!localId.startsWith(kind + '-')) return undefined
  const objectId = node.getAttribute('data-id')
  if (objectId) return objectId
  const match = localId.slice(kind.length + 1).match(/^(.+)-\d+$/)
  return match?.[1]
}

export function mermaidNodeLabel(node: Element): string {
  return diagramLabel(node.querySelector('g.label, .nodeLabel, text')?.textContent || node.textContent)
}

export function extractClickTarget(target: Element | null): DiagramClickPayload | null {
  if (!target) return null

  const note = target.closest('[data-et="note"], rect.note, text.noteText')
  if (note) {
    const group = note.matches('[data-et="note"]') ? note : note.closest('g')
    const label = diagramLabel(group?.querySelector('text.noteText')?.textContent)
    return objectClick(label || 'Note')
  }

  const actor = target.closest('[data-et="participant"], rect.actor, text.actor')
  if (actor) {
    const group = actor.matches('g') ? actor : actor.closest('g')
    const actorId = group?.getAttribute('data-id') || group?.querySelector('rect.actor[name]')?.getAttribute('name')
    const label = diagramLabel(group?.querySelector('text.actor')?.textContent)
    return objectClick(label, actorId || undefined)
  }

  const message = target.closest('text.messageText')
  if (message) return objectClick(diagramLabel(message.textContent))

  const node = target.closest('g.node, g.statediagram-state, g.classGroup')
  if (!node) return null

  const classId = mermaidObjectId(node, 'classId')
  if (classId) {
    const header = diagramLabel(node.querySelector('.label-group text, text')?.textContent)
    const methods = target.closest('.methods-group')
    // Mermaid 11.14 puts each method in its own g.label and text/tspan subtree.
    const row = methods
      ? target.closest('g.label')?.querySelector('text') || target.closest('text')
      : !node.querySelector('.methods-group') && target.closest('text')
    const member = diagramLabel(row ? row.textContent : '')
    const methodName = member.match(/^[+\-#~]?([\p{L}\p{N}_.]+)\s*\(/u)?.[1]
    if (methodName && (methods || member !== header)) {
      return objectClick(header + ' :: ' + member, classId + '+' + methodName)
    }
    return objectClick(header, classId)
  }

  const id = mermaidObjectId(node, 'flowchart') || mermaidObjectId(node, 'state')
  return objectClick(mermaidNodeLabel(node), id)
}

/** A click may resolve by an object key only. Labels are presentation text. */
export function resolveNodeSource(
  sourceMap: Record<string, DiagramNodeSource> | undefined,
  _selectedLabel: string,
  candidates: string[] = [],
): DiagramNodeSource | null {
  if (!sourceMap || candidates.length !== 1) return null
  const id = candidates[0]
  return Object.prototype.hasOwnProperty.call(sourceMap, id) ? sourceMap[id] : null
}

