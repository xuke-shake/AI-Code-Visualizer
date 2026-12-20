import { expect, it } from 'vitest'
import cases from '../../../docs/Issue12_联调第四次返修复验/expectation-cases.json'
import { validExpectation } from './scenarioExport'

it.each(cases)('业务预期 $value', ({ value, valid }) => {
  expect(validExpectation(value)).toBe(valid)
})
