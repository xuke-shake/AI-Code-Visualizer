// @vitest-environment jsdom
import { mount, flushPromises } from '@vue/test-utils'
import { it, expect, vi } from 'vitest'
import QuestionPanel from './QuestionPanel.vue'

const sample = vi.hoisted(() => ({
  id: 31, project_id: 2, question: '两个分支', status: 'answered', answer: '返回结果 [1][2]',
  created_at: '2026-12-16T00:00:00Z', evidence: [], inference: { branch_check: 'unverified' },
}))
vi.mock('@/api/qa', () => ({
  askProjectApi: async () => sample,
  fetchQuestionHistoryApi: async () => [sample],
  fetchQuestionApi: async () => sample,
}))

it('提交和重新打开历史记录均提示未核验的复合结论', async () => {
  const open = () => mount(QuestionPanel, { props: { projectId: '2', ready: true } })
  const first = open()
  await first.get('textarea').setValue(sample.question)
  await first.get('form').trigger('submit')
  await flushPromises()
  expect(first.get('.qa-response').text()).toContain('分支结论待核验')
  first.unmount()
  const history = open()
  await flushPromises()
  await history.get('.qa-history button').trigger('click')
  await flushPromises()
  expect(history.get('.qa-answer').text()).toBe(sample.answer)
  expect(history.get('.qa-response').text()).toContain('分支结论待核验')
  history.unmount()
})

it('拒答和重开旧记录都不显示未经证实的数字', async () => {
  const saved = { ...sample }
  try {
    Object.assign(sample, { status: 'insufficient_evidence', answer: '本周有888笔订单。' })
    for (const history of [false, true]) {
      const w = mount(QuestionPanel, { props: { projectId: '2', ready: true } })
      await flushPromises()
      if (history) await w.get('.qa-history button').trigger('click')
      else {
        await w.get('textarea').setValue(sample.question)
        await w.get('form').trigger('submit')
      }
      await flushPromises()
      expect(w.get('.qa-answer').text()).toContain('证据不足')
      expect(w.text()).not.toContain('888')
      w.unmount()
    }
  } finally {
    Object.assign(sample, saved)
  }
})
