import type { DiagramNodeSource } from '@/types'

export interface DiagramClickPayload {
  label: string
  nodeId?: string
  candidates: string[]
}

function normalizeText(raw: string | null | undefined): string {
  return (raw || '').replace(/\s+/g, ' ').trim()
}

function stripMermaidId(rawId: string): string {
  if (!rawId) return ''
  let id = rawId.trim()
  id = id.replace(/^(?:flowchart|state|classId|class)-/, '')
  id = id.replace(/-\d+$/, '')
  return id.trim()
}

function cleanMethodName(raw: string): string {
  return raw
    .replace(/^[+\-#~]\s*/, '')
    .replace(/\([^)]*\)\s*$/, '')
    .trim()
}

function uniqueKeys(items: Array<string | null | undefined>): string[] {
  const seen = new Set<string>()
  const result: string[] = []
  for (const item of items) {
    const value = normalizeText(item)
    if (value && !seen.has(value)) {
      seen.add(value)
      result.push(value)
    }
  }
  return result
}

/** 从四类 Mermaid 图（流程图/时序图/状态图/架构类图）的点击 DOM 中提取对象标识与候选匹配键 */
export function extractClickTarget(target: Element | null): DiagramClickPayload | null {
  if (!target) return null

  // 1. 架构图 / 类图 (classDiagram)：支持点击类框或类内具体方法行
  const classGroup = target.closest('g[id^="classId-"], g.classGroup')
  if (classGroup) {
    const rawId = classGroup.getAttribute('id') || ''
    const classId = stripMermaidId(rawId)
    const clickedTextEl = target.closest('text, tspan')
    const clickedText = normalizeText(clickedTextEl?.textContent)
    const allTexts = Array.from(classGroup.querySelectorAll('text'))
      .map((el) => normalizeText(el.textContent))
      .filter(Boolean)
    const headerText = allTexts[0] || classId

    const isMethodClick =
      Boolean(clickedText) &&
      clickedText !== headerText &&
      (/^[+\-#~]/.test(clickedText) || /\(\)\s*$/.test(clickedText))

    if (isMethodClick) {
      const methodName = cleanMethodName(clickedText)
      const candidates = uniqueKeys([
        classId && methodName ? `${classId}+${methodName}` : '',
        methodName,
        clickedText,
        classId,
        headerText,
      ])
      return {
        label: `${headerText} :: ${clickedText}`,
        nodeId: classId && methodName ? `${classId}+${methodName}` : classId || methodName,
        candidates,
      }
    }

    const shortName = headerText.replace(/\s*\([^)]*\)\s*$/, '').trim()
    const candidates = uniqueKeys([classId, headerText, shortName])
    return {
      label: headerText || classId,
      nodeId: classId || headerText,
      candidates,
    }
  }

  // 2. 时序图 (sequenceDiagram)：参与者框、参与者文本、消息文本、Note
  const actorEl = target.closest('rect.actor, text.actor, g.actor')
  if (actorEl) {
    const parentGroup = actorEl.closest('g')
    const rectEl = actorEl.matches('rect.actor')
      ? actorEl
      : parentGroup?.querySelector('rect.actor') || null
    const textEl = actorEl.matches('text.actor')
      ? actorEl
      : parentGroup?.querySelector('text.actor') || null
    const actorName = normalizeText(rectEl?.getAttribute('name') || actorEl.getAttribute('name'))
    const label = normalizeText(textEl?.textContent || actorEl.textContent) || actorName
    const candidates = uniqueKeys([actorName, label])
    if (candidates.length > 0) {
      return { label: label || actorName, nodeId: actorName || label, candidates }
    }
  }

  const seqText = target.closest('text.messageText, text.noteText')
  if (seqText) {
    const label = normalizeText(seqText.textContent)
    if (label) {
      return { label, nodeId: label, candidates: uniqueKeys([label, cleanMethodName(label)]) }
    }
  }

  // 3. 状态图 (stateDiagram-v2) & 流程图 (flowchart)
  const genericNode = target.closest('g.statediagram-state, g[id^="state-"], g.node, g[class*="node"]')
  if (genericNode) {
    const rawId = genericNode.getAttribute('id') || ''
    const nodeId = stripMermaidId(rawId)
    const label = normalizeText(
      genericNode.querySelector('text')?.textContent || genericNode.textContent,
    )
    const candidates = uniqueKeys([nodeId, label, rawId])
    if (candidates.length > 0) {
      return {
        label: label || nodeId || rawId,
        nodeId: nodeId || label || rawId,
        candidates,
      }
    }
  }

  return null
}

/** 按候选键优先级在 sourceMap 中查找对应源码位置 */
export function resolveNodeSource(
  sourceMap: Record<string, DiagramNodeSource> | undefined,
  selectedLabel: string,
  candidates: string[] = [],
): DiagramNodeSource | null {
  if (!sourceMap) return null
  const keys = uniqueKeys([...candidates, selectedLabel])
  for (const key of keys) {
    if (key in sourceMap) return sourceMap[key]
  }
  return null
}