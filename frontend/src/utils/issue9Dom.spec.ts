import { describe, expect, it } from 'vitest'
import { extractClickTarget } from './diagramClick'

describe('Mermaid 11.14 DOM', () => {
  it('takes exact object IDs and the whole class method row, including tspan clicks', () => {
    const h = document.createElement('div')
    h.innerHTML = `<svg id="render-17">
      <g class="node" id="render-17-flowchart-A-flowchart-B-7"><text>duplicate</text></g>
      <g class="node" id="render-17-state-State-42-1"><text>duplicate</text></g>
      <g class="node" id="render-17-classId-Outer-5">
        <g class="label-group"><g class="label"><text>Outer (main.py)</text></g></g>
        <g class="methods-group"><g class="label"><text><tspan><tspan>+outer</tspan><tspan>()</tspan></tspan></text></g></g>
      </g>
    </svg>`
    expect(extractClickTarget(h.querySelector('[id*="flowchart"] text'))?.nodeId).toBe('A-flowchart-B')
    expect(extractClickTarget(h.querySelector('[id*="state-"] text'))?.nodeId).toBe('State-42')
    expect(extractClickTarget(h.querySelector('.methods-group tspan tspan'))?.nodeId).toBe('Outer+outer')
    expect(extractClickTarget(h.querySelector('.methods-group text'))?.nodeId).toBe('Outer+outer')
  })

  it('resolves a note box and its text to the same unlocated object', () => {
    const h = document.createElement('div')
    h.innerHTML = `<svg><g data-et="note" data-id="i0"><rect class="note"></rect>
      <text class="noteText"><tspan>alpha.py</tspan></text></g></svg>`
    const note = extractClickTarget(h.querySelector('.note'))
    expect(note).toEqual(extractClickTarget(h.querySelector('.noteText tspan')))
    expect(note?.candidates).toEqual([])
  })
})

