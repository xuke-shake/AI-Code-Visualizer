import { prepareUpload } from '@/utils/scenarioUpload'
import { http, requestData } from './http'
import { createProjectApi, parseProjectApi } from './project'

export type Mode = 'example' | 'ai' | 'rules' | 'assisted'
export const modeLabels = {
  example: '固定样例',
  ai: 'AI 生成',
  rules: '本地规则',
  assisted: '规则 + AI',
}

export interface Fields {
  title: string
  condition: string
  inputs: string
  expected: string
  rule: string
  start: number
  end: number
}

export interface Scenario {
  id: number
  revision: number
  confirmed: boolean
  stale: boolean
  deleted: boolean
  defect_blocked?: boolean
  review_warning?: string
  previously_confirmed?: boolean
  warning?: string
  canonical?: string
  dedup_notice?: string
  fields: Fields
  source: {
    file: string
    name: string
    code: string
    start: number
    end: number
    line: number
    suggestion_status?: 'provided' | 'unavailable'
    previous_review?: { confirmed: boolean; revision: number; fields: Fields }
    previous_expected?: string
    raw_reply?: string
    implicit?: boolean
    end_line: number
    version: string
    behavior: string
    decorators?: { start: number; end: number; text: string }
    owner_decorators?: { file: string; name: string; start: number; end: number; text: string }
    decorator_warning?: string
    body_record?: { behavior: string; steps: Scenario["source"]["steps"]; fields: Fields }
    call_behavior?: string
    generator_kind?: string
    suggestion: string
    mode: Mode
    steps: { test: string; taken: boolean; line: number; end_line?: number }[]
  }
  defect: null | {
    status: '待修复' | '待复验' | '已关闭'
    description: string
    original: Fields
    retests: { version: string; result: string; passed: boolean; time: string }[]
  }
}

export function editableFields(item: Scenario): Fields {
  const previous = item.source.previous_expected
  // The API keeps an unattributed historical note separate from a model suggestion.
  return previous && previous !== item.source.suggestion && !item.fields.expected
    ? { ...item.fields, expected: previous } : item.fields
}

export interface ScenarioList {
  function: { symbol_id: number; file: string; name: string; start: number; accessor: string | null; hash: string }
  items: Scenario[]
  ai_available: boolean
  example: boolean
  version: string
}

export type Sample = 'business' | 'login'

export async function createScenarioProject(input: Sample | File[]) {
  let name: string
  let zipFile: File
  if (typeof input === 'string') {
    const response = await http.get(`/api/scenarios/${input}-example.zip`, { responseType: 'blob' })
    zipFile = new File([response.data], input + '.zip', { type: 'application/zip' })
    name = input === 'login' ? '登录验证 · 测试场景示例' : '六个业务函数 · 场景评测'
  } else {
    zipFile = await prepareUpload(input)
    name =
      zipFile.name
        .replace(/\.zip$/i, '')
        .trim()
        .slice(0, 128) || 'Python 测试'
  }
  const project = await createProjectApi({ name, sourceType: 'zip', zipFile })
  const task = await parseProjectApi(project.id)
  if (task.status !== 'success')
    throw new Error('项目已创建，但解析失败。请在项目列表查看原因或重试。')
  return project.id
}

export function scenarioApi(projectId: string) {
  const base = '/api/projects/' + projectId + '/scenarios'
  return {
    list: (id: string, version: string) => requestData<ScenarioList>({ url: base, params: { function_id: id, version } }),
    generate: (id: string, version: string, mode: Mode) =>
      requestData<{ added: number; duplicates: number; notice?: string }>({
        url: base + '/generate',
        method: 'post',
        data: { function_id: id, version, mode },
      }),
    save: (item: Scenario, fields: Fields, confirm: boolean, reviewed: boolean) =>
      requestData({
        url: base + '/' + item.id,
        method: 'patch',
        data: { revision: item.revision, confirm, reviewed,
          fields: { ...fields, expected: fields.expected === editableFields(item).expected ? undefined : fields.expected },
          clear_expected: fields.expected === '' && editableFields(item).expected !== '' },
      }),
    remove: (item: Scenario) =>
      requestData({
        url: base + '/' + item.id,
        method: 'delete',
        params: { revision: item.revision },
      }),
    defect: (item: Scenario, action: string, result: string, version: string) =>
      requestData({
        url: base + '/' + item.id + '/defect',
        method: 'post',
        data: { revision: item.revision, action, result, version },
      }),
  }
}
