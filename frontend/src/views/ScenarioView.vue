<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { onBeforeRouteLeave, useRoute, useRouter } from 'vue-router'
import {
  ArrowLeft,
  Download,
  FileCode2,
  ListChecks,
  Pencil,
  Trash2,
  Settings2,
  ChevronRight,
  Check,
  Circle,
  ArrowRight,
  X,
  FileUp,
} from 'lucide-vue-next'
import { entryFunction, locateFunction, functionQuery } from '@/utils/functionIdentity'
import { fetchScenarioFunctions as fetchFunctionsApi } from '@/api/workbench'
import { editableFields, scenarioApi, modeLabels, type Mode, type Scenario, type ScenarioList, type Fields } from '@/api/scenarios'
import { downloadScenarios, exportRows, fieldLabels, needsRule, reviewDeclaration, statusOf, usesSuggestion, validExpectation } from '@/utils/scenarioExport'

import { titleOf, friendlyInputs, triggerOf } from '@/utils/scenarioSummary'

const route = useRoute()
const router = useRouter()
const project = String(route.params.projectId)
const api = scenarioApi(project)
const functions = ref<Awaited<ReturnType<typeof fetchFunctionsApi>>>([])
const functionId = ref('')
const version = ref('')
const example = ref(false)
const aiAvailable = ref(false)
const editing = ref(false)
const sourceOpen = ref(false)
const mode = ref<Mode>('rules')
const optionsDialog = ref<HTMLDialogElement>()
const fromEntry = route.query.from === 'test'
const root = ref<HTMLElement>()
const currentFunction = computed(() => functions.value.find((f) => f.id === functionId.value))
const active = computed(() => items.value.filter((row) => !row.deleted && !row.stale))
const completed = computed(() => active.value.filter((row) => statusOf(row) === '已确认').length)
const nextPending = computed(() => {
  const list = visible.value
  const at = list.findIndex((r) => r.id === current.value?.id)
  return [...list.slice(at + 1), ...list.slice(0, Math.max(0, at))].find(
    (r) => statusOf(r) === '待确认' && !r.deleted,
  )
})
const suggestedStart = computed(() => source.value?.steps[0]?.line ?? source.value?.line)
const readOnly = computed(() => busy.value || current.value?.stale || current.value?.deleted)
const blocked = computed(() => !!source.value?.decorator_warning || (!!current.value?.warning && !changed.value))

const items = ref<Scenario[]>([])
const filter = ref('全部')
const current = ref<Scenario>()
const draft = ref<Fields>()
const reviewed = ref(false)
const busy = ref(false)
const message = ref('')
const error = ref('')
const picked = ref<number[]>([])
const range = ref('all')
const format = ref('md')
const exportDialog = ref<HTMLDialogElement>()
const leaveDialog = ref<HTMLDialogElement>()
const deleteDialog = ref<HTMLDialogElement>()
const report = ref('')
const retestVersion = ref('')
const source = computed(() => current.value?.source)
const visible = computed(() =>
  items.value.filter((item) => {
    if (filter.value === '关联缺陷') return !!item.defect
    return !item.deleted && (filter.value === '全部' || statusOf(item) === filter.value)
  }),
)
const dirty = computed(
  () => !!draft.value && JSON.stringify(draft.value) !== JSON.stringify(current.value && editableFields(current.value)),
)
const changed = computed(() => {
  const before = current.value && editableFields(current.value)
  const after = draft.value
  if (!before || !after) return false
  return (Object.keys(before) as (keyof Fields)[]).some(
    (k) => k !== 'title' && after[k] !== before[k],
  )
})
const validRange = computed(() => {
  const f = draft.value
  const s = source.value
  return (
    f &&
    s &&
    Number.isInteger(f.start) &&
    Number.isInteger(f.end) &&
    s.start <= f.start &&
    f.start <= f.end &&
    f.end <= s.end
  )
})
const includesExit = computed(
  () =>
    !!draft.value &&
    !!source.value &&
    validRange.value &&
    draft.value.start <= (suggestedStart.value ?? source.value.line) &&
    draft.value.end >= source.value.end_line,
)
const confirmed = computed(() => current.value && statusOf(current.value) === '已确认' && !changed.value)
const needsEvidence = computed(() => !!source.value && !!draft.value && needsRule(source.value, draft.value))
const selectedRows = computed(() => exportRows(items.value, range.value, picked.value))

function select(item?: Scenario) {
  editing.value = false
  sourceOpen.value = false
  current.value = item
  draft.value = item && { ...editableFields(item) }
  reviewed.value = false
  report.value = ''
  retestVersion.value = ''
}
watch(
  () => {
    const f = draft.value
    return f && [f.inputs, f.expected, f.condition, f.start, f.end, f.rule].join('\u0000')
  },
  () => {
    reviewed.value = false
  },
)

async function run(action: () => Promise<void>) {
  if (busy.value) return false
  busy.value = true
  message.value = ''
  error.value = ''
  try {
    await action()
    return true
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '操作失败，请重试'
    return false
  } finally {
    busy.value = false
  }
}

type Fn = (typeof functions.value)[number]

async function readFunction(fn: Fn) {
  if (!fn.version) throw new Error('缺少索引版本，请重新解析并选择函数。')
  const data = await api.list(fn.id, fn.version)
  const identity = data.function
  if (data.version !== fn.version || String(identity.symbol_id) !== fn.id ||
      identity.name !== fn.name || identity.file !== fn.filePath || identity.start !== fn.startLine ||
      identity.hash !== fn.hash || (identity.accessor || '') !== (fn.accessor || ''))
    throw Object.assign(new Error('函数身份已变化'), {status: 409})
  return data
}

function clearSelection() {
  functionId.value = version.value = ''
  items.value = []
  picked.value = []
  example.value = false
  select()
}

async function loadFunction() {
  const original = currentFunction.value
  if (!original) throw new Error('请重新选择函数。')
  try {
    return await readFunction(original)
  } catch (e) {
    if ((e as {status?: number}).status !== 409) throw e
  }
  clearSelection()
  functions.value = await fetchFunctionsApi(project)
  const match = locateFunction(functions.value, original)
  if (!match) throw new Error('索引已变化，原函数无法唯一定位，请在上方重新选择。')
  const data = await readFunction(match)
  functionId.value = match.id
  await rememberFunction()
  message.value = '源码索引已更新，已重新定位所选函数'
  return data
}

function showList(data: ScenarioList, preferred?: number) {
  items.value = data.items
  example.value = data.example
  aiAvailable.value = data.ai_available
  version.value = data.version
  picked.value = picked.value.filter((id) =>
    items.value.some((item) => item.id === id && !item.deleted),
  )
  select(
    visible.value.find((item) => item.id === preferred) ??
      visible.value.find((item) => statusOf(item) === '待确认' && !item.deleted) ??
      visible.value[0],
  )
}

async function reload(preferred?: number) {
  showList(await loadFunction(), preferred)
}

async function switchFunction(target: { projectId: string; fn: Fn }, saveDraft: boolean) {
  await run(async () => {
    if (target.projectId !== String(route.params.projectId)) throw new Error('项目已变化，请重新选择。')
    // The PATCH belongs to the open record. A failed PATCH leaves its editor intact.
    if (saveDraft) await persistCurrent(false)
    clearSelection()
    filter.value = '全部'
    mode.value = 'rules'
    try {
      const match = locateFunction(functions.value, target.fn)
      if (!match) throw new Error('原目标无法唯一定位')
      functionId.value = match.id
      await reload()
      await rememberFunction()
      if (saveDraft) message.value = '原场景草稿已保存，已切换到所选函数'
    } catch (cause) {
      clearSelection()
      await router.replace({ query: { project, reselect: '1', from: route.query.from, returnTo: route.query.returnTo } })
      const reason = cause instanceof Error ? cause.message : '目标函数无法核验'
      throw new Error((saveDraft ? '原场景草稿已保存。' : '') + reason + '，请重新选择函数。')
    }
  })
}

async function generate(mode: Mode) {
  if (!(await canLeave())) return
  await run(async () => {
    let result
    try {
      result = await api.generate(functionId.value, version.value, mode)
    } catch (e) {
      if ((e as {status?: number}).status === 409) await reload(current.value?.id)
      throw e
    }
    filter.value = '全部'
    await reload()
    if (result.added)
      select(
        visible.value.find((row) => row.source.mode === mode && statusOf(row) === '待确认') ??
          current.value,
      )
    message.value = '新增 ' + result.added + ' 条草稿，跳过 ' + result.duplicates + ' 条重复场景' + (result.notice ? '。' + result.notice : '')
  })
}

async function persistCurrent(confirm: boolean) {
  const item = current.value
  const fields = draft.value
  if (!item || !fields || !validRange.value) throw new Error('请输入函数范围内有效的起止行号')
  await api.save(item, fields, confirm, reviewed.value)
  return item
}

async function save(confirm = false) {
  return run(async () => {
    const next = confirm ? nextPending.value?.id : undefined
    const item = await persistCurrent(confirm)
    await reload(next ?? item.id)
    if (confirm && !visible.value.length) {
      filter.value = '全部'
      select(items.value.find((r) => r.id === item.id))
    }
    message.value = confirm
      ? next
        ? '已确认并保存，已切换到下一条'
        : '已确认并保存'
      : current.value && statusOf(current.value) === '已确认'
        ? '修改已保存'
        : '草稿已保存'
    root.value?.scrollTo(0, 0)
  })
}

let resolveLeave: ((choice: string) => void) | undefined
function settleLeave(choice: 'stay' | 'save' | 'discard') {
  const resolve = resolveLeave
  if (!resolve) return
  resolveLeave = undefined
  leaveDialog.value?.close()
  resolve(choice)
}

async function leaveDecision() {
  if (busy.value || resolveLeave) return 'stay'
  if (!dirty.value) return 'clean'
  return new Promise<string>(resolve => {
    resolveLeave = resolve
    leaveDialog.value?.showModal()
  })
}
async function canLeave() {
  const decision = await leaveDecision()
  if (decision === 'clean') return true
  if (decision === 'save') return save()
  if (decision === 'discard') {
    select(current.value)
    return true
  }
  return false
}

async function choose(item: Scenario) {
  if (item.id === current.value?.id || !(await canLeave())) return
  error.value = message.value = ''
  select(items.value.find((row) => row.id === item.id))
}

async function changeFilter(event: Event) {
  const target = event.target as HTMLSelectElement
  const next = target.value
  target.value = filter.value
  if (!(await canLeave())) return
  filter.value = next
  select(visible.value[0])
}

async function changeFunction(event: Event) {
  const target = event.target as HTMLSelectElement
  const selected = functions.value.find(fn => fn.id === target.value)
  target.value = functionId.value
  if (!selected) return
  const destination = { projectId: project, fn: { ...selected } }
  const decision = await leaveDecision()
  if (decision !== 'stay') await switchFunction(destination, decision === 'save')
}

function remove() {
  const item = current.value
  if (!item) return
  deleteDialog.value?.close()
  run(async () => {
    await api.remove(item)
    filter.value = '全部'
    await reload()
    message.value = '已删除场景'
  })
}

function defect(action: string) {
  const item = current.value
  if (!item) return
  run(async () => {
    await api.defect(item, action, report.value, retestVersion.value)
    await reload(item.id)
    message.value = '缺陷记录已更新'
  })
}

async function openExport() {
  if (!(await canLeave())) return
  range.value = picked.value.length ? 'selected' : 'all'
  exportDialog.value?.showModal()
}
function download() {
  exportDialog.value?.close()
  run(async () => {
    const oldVersion = version.value
    const fresh = await loadFunction()
    if (oldVersion !== fresh.version) {
      showList(fresh)
      throw new Error('已重新定位函数，请核对新索引中的场景后再次导出。')
    }
    const rows = exportRows(fresh.items, range.value, picked.value)
    if (JSON.stringify(rows) !== JSON.stringify(selectedRows.value)) {
      showList(fresh, current.value?.id)
      throw new Error('场景内容已更新，请检查后重新导出')
    }
    downloadScenarios(rows, format.value)
    message.value = '已导出 ' + rows.length + ' 条场景'
  })
}
function beforeUnload(event: BeforeUnloadEvent) {
  if (dirty.value) {
    event.preventDefault()
    event.returnValue = true
  }
}
async function returnToWorkspace() {
  // Decide before moving. A rejected popstate would schedule a second history traversal.
  if (!(await canLeave())) return
  if (fromEntry) return router.push('/scenarios')
  const path = '/workspace/' + project
  const raw = route.query.returnTo
  const origin = typeof raw === 'string' && router.resolve(raw).path === path ? raw : path
  const back = window.history.state?.back
  if (back === origin || (back === path && origin === path)) router.back()
  else void router.push(origin)
}

async function rememberFunction() {
  const fn = currentFunction.value
  if (!fn) return
  const query = { ...route.query, ...functionQuery(fn, project) } as typeof route.query
  delete query.start
  delete query.reselect
  await router.replace({ query })
}

// The departure snapshot lives on this scenario entry, including across reloads.
const scenarioOrigin = window.history.state?.scenarioOrigin
onBeforeRouteLeave(async to => {
  if (!(await canLeave())) return false
  const state = window.history.state
  if (scenarioOrigin && to.fullPath === scenarioOrigin.origin && state?.current === to.fullPath
      && state.position === scenarioOrigin.position) {
    window.history.replaceState({ ...state, scenarioReturn: scenarioOrigin }, '')
  }
  return true
})
onBeforeUnmount(() => window.removeEventListener('beforeunload', beforeUnload))
onMounted(async () => {
  window.addEventListener('beforeunload', beforeUnload)
  await run(async () => {
    functions.value = await fetchFunctionsApi(project)
    const selected = entryFunction(functions.value, route.query, project)
    if (!selected && ('fn' in route.query || route.query.reselect || route.query.project)) {
      throw new Error('所选函数无法核验或索引已变化，请在上方重新选择函数。')
    }
    functionId.value = selected?.id ?? ''
    if (!functionId.value) throw new Error('未找到可分析的函数，请先解析包含 Python 函数的项目。')
    await reload()
    const autoGenerate = route.query.start === '1'
    await rememberFunction()
    if (autoGenerate) {
      if (!items.value.length) {
        await api.generate(functionId.value, version.value, example.value ? 'example' : 'rules')
        await reload()
      }
    }
  })
})

function clearFilter() {
  filter.value = '全部'
  select(visible.value[0])
}
function openSettings() {
  mode.value = example.value ? 'example' : 'rules'
  optionsDialog.value?.showModal()
}
function regenerate() {
  optionsDialog.value?.close()
  generate(mode.value)
}
function suggestRange() {
  if (!draft.value || !source.value || !suggestedStart.value) return
  draft.value.start = suggestedStart.value
  draft.value.end = source.value.end_line
  editing.value = true
  sourceOpen.value = true
}
async function skip() {
  const row = nextPending.value
  if (row) await choose(row)
  root.value?.scrollTo(0, 0)
}
</script>
<template>
  <main ref="root" class="review">
    <header>
      <button
        class="plain back"
        :disabled="busy"
        @click="returnToWorkspace()"
      >
        <ArrowLeft :size="17" />{{ fromEntry ? '换文件' : '工作台' }}
      </button>
      <h1>测试场景</h1>
      <select
        v-if="functions.length"
        :value="functionId"
        aria-label="当前函数"
        :disabled="busy"
        @change="changeFunction"
      >
        <option v-if="!functionId" value="" disabled>请重新选择函数</option>
        <option v-for="fn in functions" :key="fn.id" :value="fn.id">
          {{ fn.name }}() · {{ fn.filePath }} · 第 {{ fn.startLine }} 行
        </option>
      </select>
      <div class="actions">
        <button class="plain" :disabled="busy || !version" @click="openSettings">
          <Settings2 :size="16" />生成设置
        </button>
        <button :disabled="busy || !items.some((r) => !r.deleted)" @click="openExport">
          <Download :size="15" />导出
        </button>
      </div>
    </header>
    <div v-if="error || message || busy" role="status" :class="['feedback', { bad: error }]">
      {{ busy ? '正在处理，请稍候…' : error || message }}
    </div>
    <div v-if="version" class="workspace">
      <aside v-if="items.length">
        <section class="progress">
          <div>
            <strong>本函数已确认</strong><span>{{ completed }} / {{ active.length }}</span>
          </div>
          <progress
            :value="completed"
            :max="active.length || 1"
            aria-label="本函数确认进度"
          ></progress>
          <select :value="filter" aria-label="筛选场景" :disabled="busy" @change="changeFilter">
            <option
              v-for="name in ['全部', '待确认', '已确认', '已过期', '关联缺陷']"
              :key="name"
              :value="name"
            >
              {{ name === '全部' ? '全部场景' : name }}
            </option>
          </select>
        </section>
        <nav aria-label="场景列表">
          <button
            v-for="row in visible"
            :key="row.id"
            class="row"
            :aria-current="row.id === current?.id"
            :disabled="busy"
            @click="choose(row)"
          >
            <Check v-if="statusOf(row) === '已确认'" :size="16" class="good" /><Circle
              v-else
              :size="13"
            />
            <span
              >{{ titleOf(row)
              }}<small
                >{{ row.deleted ? '已移除' : statusOf(row)
                }}{{ row.defect ? ' · ' + row.defect.status : ''
                }}{{
                  items.some((other) => other.source.mode !== row.source.mode)
                    ? ' · ' + modeLabels[row.source.mode]
                    : ''
                }}</small
              ></span
            >
          </button>
        </nav>
      </aside>
      <article v-if="current && source && draft">
        <div class="heading">
          <h2>{{ titleOf(current) }}</h2>
          <b :class="{ ok: confirmed && !current.stale }">{{
            current.deleted ? '已移除' : current.stale ? '已过期' : confirmed ? '已确认' : '待确认'
          }}</b>
          <button
            v-if="!current.deleted && !current.stale"
            class="plain right"
            :disabled="busy"
            @click="editing = !editing"
          >
            <Pencil :size="14" />{{ editing ? '收起编辑' : '编辑' }}
          </button>
          <button
            v-else-if="current.stale && !current.deleted"
            class="plain danger right"
            :disabled="busy"
            @click="deleteDialog?.showModal()"
          >
            删除
          </button>
        </div>
        <p v-if="current.stale" class="warning">
          函数已变更，当前显示历史记录。请在生成设置中重新生成。
        </p>
        <p v-if="blocked" class="warning" role="alert">
          {{ current.warning }}
          <button
            v-if="!readOnly && (draft.start > (suggestedStart ?? source.line) || !includesExit)"
            class="plain"
            @click="suggestRange"
          >
            预览建议范围（第 {{ suggestedStart }}–{{ source.end_line }} 行）
          </button>
        </p>
        <fieldset v-if="editing" :disabled="readOnly" class="edit">
          <label>场景名称<input v-model="draft.title" maxlength="120" /></label>
          <label>触发条件<textarea v-model="draft.condition" rows="2" maxlength="1000" /></label>
          <button
            v-if="current.canonical && draft.condition !== current.canonical"
            class="plain"
            @click="draft.condition = current.canonical"
          >
            恢复源码条件
          </button>
          <label>示例输入<textarea v-model="draft.inputs" rows="2" maxlength="2000" /></label>
          <button class="plain danger" @click="deleteDialog?.showModal()">
            <Trash2 :size="14" />删除场景
          </button>
        </fieldset>
        <dl>
          <template v-if="!editing">
            <dt>触发条件</dt>
            <dd>
              {{
                draft.condition === current.fields.condition ? triggerOf(current) : draft.condition
              }}
            </dd>
            <dt>示例输入</dt>
            <dd>{{ friendlyInputs(draft.inputs, source) }}</dd>
          </template>
          <dt>{{ fieldLabels.result }}</dt>
          <dd>
            <code>{{ source.call_behavior || source.behavior }}</code>
          </dd>
          <template v-if="source.owner_decorators">
            <dt>类装饰器依据</dt>
            <dd>
              {{ source.owner_decorators.file }} / {{ source.owner_decorators.name }}
              第 {{ source.owner_decorators.start }}–{{ source.owner_decorators.end }} 行
              <pre>{{ source.owner_decorators.text }}</pre>
            </dd>
          </template>
          <template v-if="!editing && draft.rule"
            ><dt>{{ fieldLabels.rule }}</dt>
            <dd>{{ draft.rule }}</dd></template
          >
        </dl>
        <section class="source">
          <button class="plain" :aria-expanded="sourceOpen" @click="sourceOpen = !sourceOpen">
            <FileCode2 :size="16" />{{ sourceOpen ? '收起源码' : '查看源码依据' }} · 第
            {{ draft.start }}–{{ draft.end }} 行
            <ChevronRight :size="15" :class="{ turn: sourceOpen }" />
          </button>
          <div v-if="sourceOpen" class="evidence">
            <strong>{{ source.file }} · {{ source.name }}()</strong>
            <small>{{ modeLabels[source.mode] }} · {{ source.version }}</small>
            <div class="code" tabindex="0" aria-label="函数源码，蓝色为引用范围">
              <div
                v-for="(line, i) in source.code.split('\n')"
                :key="i"
                :class="{
                  hit:
                    validRange && i + source.start >= draft.start && i + source.start <= draft.end,
                }"
              >
                <span>{{ i + source.start }}</span
                ><code>{{ line }}</code>
              </div>
            </div>
            <strong>{{ source.generator_kind ? '迭代体内的源码路径（待分析）' : '执行路径' }}</strong>
            <ol>
              <li v-for="step in source.steps" :key="step.line">
                第 {{ step.line }}{{ step.end_line ? '–' + step.end_line : '' }} 行 · <code>{{ step.test }}</code>
                {{ step.taken ? '成立' : '不成立' }}
              </li>
              <li v-if="source.generator_kind && source.implicit">迭代体源码结束于第 {{ source.end }} 行，迭代结果待分析。</li>
              <li v-else-if="source.implicit">函数在第 {{ source.end }} 行结束，此路径未执行显式返回，隐式返回 None。</li>
              <li v-else>{{ source.behavior }}</li>
            </ol>
            <fieldset v-if="editing" :disabled="readOnly" class="range">
              <label
                >起始行<input
                  v-model.number="draft.start"
                  type="number"
                  :min="source.start"
                  :max="source.end"
              /></label>
              <label
                >结束行<input
                  v-model.number="draft.end"
                  type="number"
                  :min="source.start"
                  :max="source.end"
              /></label>
            </fieldset>
            <button v-else-if="!readOnly" class="plain" @click="editing = true">
              修改引用行号
            </button>
          </div>
        </section>
        <p v-if="!validRange" class="warning">
          请输入 {{ source.start }}–{{ source.end }} 范围内的行号，起始行不能大于结束行。
        </p>
        <p v-else-if="!includesExit" class="warning">
          请补齐路径依据，第 {{ suggestedStart }}–{{ source.end_line }} 行包含前置条件和结果。
          <button v-if="!readOnly" class="plain" @click="suggestRange">恢复完整范围</button>
        </p>
        <p v-if="current.dedup_notice">{{ current.dedup_notice }}</p>
        <fieldset v-if="editing || !confirmed" :disabled="readOnly" class="edit">
          <label>
            {{ usesSuggestion(source, draft.expected) ? '独立规则说明或需求编号（必填）' : '规则说明（选填）' }}
            <input v-model="draft.rule" maxlength="500" placeholder="业务规则或需求编号" />
          </label>
        </fieldset>
        <fieldset class="expectation" :disabled="readOnly">
          <label
            >{{ fieldLabels.expected }}
            <small v-if="source.suggestion && draft.expected === source.suggestion && !confirmed">{{
              source.mode === 'example' ? '示例建议' : 'AI 建议，请核对'
            }}</small>
            <textarea
              v-if="!confirmed || editing"
              v-model="draft.expected"
              rows="2"
              maxlength="1000"
              placeholder="按业务规则，这种情况应该怎么处理？"
            ></textarea>
            <span v-else class="saved">{{ draft.expected }}</span>
          </label>
          <p v-if="source.mode === 'ai' || source.mode === 'assisted'">{{ fieldLabels.suggestion }}：{{ source.suggestion || '未提供' }}</p>
          <details v-if="source.previous_review"><summary>查看复核前的历史确认</summary>
            <p>版本 {{ source.previous_review.revision }} · {{ fieldLabels.previous_expected }}：{{ source.previous_review.fields.expected }}</p>
            <p>{{ fieldLabels.previous_rule }}：{{ source.previous_review.fields.rule || '未填写' }}</p>
          </details>
          <p v-if="current.previously_confirmed" class="warning">历史记录曾确认，请根据核对提示复核原记录。</p>
          <p v-if="changed && !validExpectation(draft.expected)" class="warning">请补写该条件下应发生的业务结果。</p>
          <p v-if="needsEvidence" class="warning">沿用 AI 原建议时，请填写独立业务规则或需求编号，或实质修正预期后重新核对。</p>
          <p v-if="source.previous_expected" class="warning">历史记录缺少可核实的预期来源，请复核原文：{{ source.previous_expected }}</p>
          <details v-if="source.raw_reply">
            <summary>查看模型原始回复</summary>
            <pre class="model-reply">{{ source.raw_reply }}</pre>
          </details>
          <label v-if="!confirmed && !current.stale && !current.deleted" class="check"
            ><input v-model="reviewed" type="checkbox" />{{ reviewDeclaration }}</label
          >
        </fieldset>
        <div v-if="dirty" class="buttons draft">
          <small>修改未保存</small>
          <button class="plain" :disabled="busy" @click="select(current)">取消修改</button>
          <button :disabled="busy || !validRange" @click="save()">
            {{ confirmed ? '保存修改' : '保存草稿' }}
          </button>
        </div>
        <footer v-if="!current.deleted && !current.stale">
          <button v-if="nextPending" class="plain" :disabled="busy" @click="skip">
            {{ confirmed ? '下一条待确认' : '暂时跳过' }}
          </button>
          <button
            v-if="!confirmed"
            class="primary right"
            :disabled="busy || !reviewed || needsEvidence || !validExpectation(draft.expected) || !includesExit || !!source.generator_kind || blocked"
            @click="save(true)"
          >
            {{ nextPending ? '确认并查看下一条' : '确认并保存'
            }}<ArrowRight v-if="nextPending" :size="15" /><Check v-else :size="15" />
          </button>
          <button
            v-else-if="!nextPending && !editing"
            class="right primary"
            :disabled="busy"
            @click="openExport"
          >
            <Download :size="15" />导出场景
          </button>
        </footer>
        <details
          v-if="current.defect || (confirmed && !current.stale)"
          :key="current.id"
          class="defect"
          :open="!!current.defect"
        >
          <summary>
            {{
              current.defect
                ? '关联缺陷 · ' + current.defect.status
                : '发现实际结果与预期不符？记录缺陷'
            }}
          </summary>
          <fieldset :disabled="busy || dirty">
            <template v-if="!current.defect">
              <input
                v-model="report"
                aria-label="缺陷描述"
                placeholder="描述实际行为和业务预期的差异"
              />
              <button :disabled="!report.trim()" @click="defect('report')">记录缺陷</button>
            </template>
            <template v-else>
              <p>{{ current.defect.description }}</p>
              <small
                >原依据 第 {{ current.defect.original.start }}–{{ current.defect.original.end }} 行
                · 原输入 {{ current.defect.original.inputs }} · 预期
                {{ current.defect.original.expected }}</small
              >
              <p v-for="(attempt, index) in current.defect.retests" :key="index">
                {{ attempt.version }} · {{ attempt.passed ? '通过' : '失败' }} ·
                {{ attempt.result }}
              </p>
              <button v-if="current.defect.status === '待修复'" :disabled="current.defect_blocked" @click="defect('fixed')">
                标记为待复验
              </button>
              <template v-if="current.defect.status === '待复验'">
                <input
                  v-model="retestVersion"
                  placeholder="复验源码版本"
                  aria-label="复验源码版本"
                />
                <input v-model="report" placeholder="实际复验结果" aria-label="实际复验结果" />
                <div class="buttons">
                  <button
                    :disabled="current.defect_blocked || !report.trim() || !retestVersion.trim()"
                    @click="defect('failed')"
                  >
                    未通过
                  </button>
                  <button
                    class="primary"
                    :disabled="current.defect_blocked || !report.trim() || !retestVersion.trim()"
                    @click="defect('passed')"
                  >
                    通过并关闭
                  </button>
                </div>
              </template>
            </template>
          </fieldset>
        </details>
      </article>
      <section v-else-if="!busy" class="empty" :class="{ wide: !items.length }">
        <ListChecks :size="34" />
        <h2>
          {{
            filter === '全部' ? '为 ' + currentFunction?.name + '() 生成测试场景' : '没有匹配的场景'
          }}
        </h2>
        <button
          v-if="filter === '全部'"
          class="primary"
          @click="generate(example ? 'example' : 'rules')"
        >
          {{ example ? '载入登录示例' : '生成测试场景' }}
        </button>
        <button v-else @click="clearFilter">查看全部</button>
      </section>
    </div>
    <section v-else-if="!busy" class="empty">
      <button @click="router.push('/scenarios')"><FileUp :size="17" />选择其他文件</button>
    </section>
    <dialog ref="optionsDialog">
      <div class="heading">
        <h2>生成设置</h2>
        <button class="plain right" aria-label="关闭设置" @click="optionsDialog?.close()">
          <X :size="17" />
        </button>
      </div>
      <label
        >生成方式<select v-model="mode">
          <option v-if="example" value="example">固定登录示例</option>
          <option value="rules">本地规则</option>
          <option value="assisted">规则 + AI 建议</option>
          <option value="ai">AI 直接生成</option>
        </select></label
      >
      <p>
        {{
          mode === 'example'
            ? '使用三条固定登录场景。'
            : mode === 'rules'
              ? '根据源码提取分支和示例输入，不调用模型。'
              : mode === 'assisted'
                ? '将函数源码和路径发给团队配置的模型，补充业务预期建议。'
                : '将函数源码和路径发给团队配置的模型生成场景。'
        }}
      </p>
      <p v-if="!aiAvailable && (mode === 'ai' || mode === 'assisted')">
        使用 AI 需要团队后端启用模型并配置 API Key。
      </p>
      <p>只处理 {{ currentFunction?.name }}()。不同方式的结果分开保存，保留已有修改。</p>
      <div class="buttons">
        <button @click="optionsDialog?.close()">取消</button
        ><button class="primary" @click="regenerate">生成场景</button>
      </div>
    </dialog>
    <dialog ref="exportDialog">
      <h2>导出 {{ currentFunction?.name }}() 的场景</h2>
      <label
        >范围<select v-model="range">
          <option value="all">全部未过期</option>
          <option value="confirmed">仅已确认</option>
          <option value="selected">手动勾选</option>
        </select></label
      >
      <section v-if="range === 'selected'" class="pick">
        <label v-for="row in items.filter((item) => !item.deleted)" :key="row.id" class="check">
          <input v-model="picked" type="checkbox" :value="row.id" />{{ titleOf(row) }} ·
          {{ statusOf(row) }} · {{ modeLabels[row.source.mode] }}
        </label>
      </section>
      <label
        >格式<select v-model="format">
          <option value="md">Markdown</option>
          <option value="json">JSON</option>
        </select></label
      >
      <p v-if="!selectedRows.length">没有可导出的记录，请调整范围或选择场景。</p>
      <div class="buttons">
        <button @click="exportDialog?.close()">取消</button
        ><button class="primary" :disabled="!selectedRows.length" @click="download">
          导出 {{ selectedRows.length }} 条
        </button>
      </div>
    </dialog>
    <dialog
      ref="leaveDialog"
      @cancel.prevent="settleLeave('stay')"
    >
      <h2>有未保存的修改</h2>
      <div class="buttons">
        <button @click="settleLeave('stay')">继续编辑</button
        ><button @click="settleLeave('discard')">放弃修改</button
        ><button class="primary" @click="settleLeave('save')">保存</button>
      </div>
    </dialog>
    <dialog ref="deleteDialog">
      <h2>删除「{{ current?.fields.title }}」？</h2>
      <p v-if="current?.defect">关联缺陷仍可在「关联缺陷」筛选中查看。</p>
      <div class="buttons">
        <button @click="deleteDialog?.close()">取消</button
        ><button class="danger" @click="remove">确认删除</button>
      </div>
    </dialog>
  </main>
</template>

<style scoped>
.model-reply { white-space: pre-wrap; overflow-wrap: anywhere; }
.review {
  height: 100%;
  overflow: auto;
  background: #f5f7fb;
  color: #1d314e;
  font:
    14px/1.5 system-ui,
    sans-serif;
}
header,
.actions,
footer,
.buttons,
.heading,
button,
.check,
.range,
.progress div {
  display: flex;
  align-items: center;
  gap: 10px;
}
header,
.actions,
footer,
.buttons,
.heading {
  flex-wrap: wrap;
}
header {
  padding: 12px 3%;
  background: white;
  border-bottom: 1px solid #dfe5ef;
  gap: 12px;
}
h1,
h2,
p,
dl,
dd,
ol {
  margin: 0;
}
h1 {
  font-size: 17px;
  white-space: nowrap;
}
h2 {
  font-size: 19px;
  line-height: 1.35;
  overflow-wrap: anywhere;
}
header select {
  max-width: min(290px, 32vw);
  width: auto;
  min-width: 0;
  text-overflow: ellipsis;
}
.actions,
.right {
  margin-left: auto;
}
button,
select,
input,
textarea {
  background: white;
  border: 1px solid #d1dbe9;
  color: inherit;
  border-radius: 8px;
  padding: 8px 12px;
  min-height: 36px;
}
button {
  justify-content: center;
  font-weight: 550;
  gap: 6px;
  font-size: 13px;
}
button:not(:disabled):hover {
  background: #f0f5ff;
  color: #174baf;
}
button:disabled {
  opacity: 0.52;
  cursor: default;
}
button.primary {
  background: #245dca;
  border-color: #245dca;
  color: white;
  padding: 9px 16px;
}
button.primary:not(:disabled):hover {
  background: #194ba6;
  color: white;
}
button.plain {
  border: 0;
  background: none;
  color: #1b57b2;
  padding: 6px;
}
button.back,
.actions .plain {
  color: #50637d;
}
button.danger {
  color: #af3342;
}
.workspace {
  max-width: 1080px;
  display: grid;
  grid-template-columns: minmax(184px, 26%) minmax(0, 1fr);
  gap: 18px;
  align-items: start;
  padding: 22px 3% 40px;
  margin: auto;
}
aside,
article,
.empty {
  border: 1px solid #dce4ef;
  border-radius: 14px;
  background: white;
  min-width: 0;
  overflow-wrap: anywhere;
}
aside {
  position: sticky;
  top: 14px;
  overflow: auto;
  max-height: calc(100vh - 28px);
}
.progress {
  padding: 16px;
}
.progress div {
  justify-content: space-between;
}
.progress span {
  color: #1b55b5;
  font-weight: 600;
}
progress {
  appearance: none;
  display: block;
  width: 100%;
  height: 6px;
  border: 0;
  background: #e6ecf6;
  border-radius: 4px;
  overflow: hidden;
  margin: 10px 0 14px;
}
progress::-webkit-progress-bar {
  background: #e6ecf6;
}
progress::-webkit-progress-value {
  background: #2662cc;
}
.progress select {
  padding: 5px 9px;
  font-size: 13px;
}
.row {
  width: 100%;
  justify-content: flex-start;
  gap: 10px;
  text-align: left;
  border: 0;
  border-radius: 0;
  border-top: 1px solid #edf0f5;
  padding: 14px 16px;
  font-size: 14px;
}
.row svg {
  color: #8391a8;
  flex: none;
}
.row[aria-current='true'] {
  background: #edf4ff;
  box-shadow: inset 3px 0 #2560ca;
  color: #154ba9;
}
.row[aria-current='true'] svg {
  color: #2560ca;
  fill: #2560ca;
}
.row .good,
.row[aria-current='true'] .good {
  color: #128265;
  fill: none;
}
small {
  font-size: 12px;
  color: #576c89;
  font-weight: 400;
}
.row small,
.evidence small {
  display: block;
  margin-top: 3px;
}
article {
  padding: 22px 24px;
}
.heading b {
  background: #fff2d6;
  color: #8b5208;
  border-radius: 6px;
  padding: 3px 7px;
  font-size: 12px;
  font-weight: 500;
}
.heading .ok {
  color: #0d6e50;
  background: #e2f8f0;
}
dl {
  display: grid;
  grid-template-columns: 72px 1fr;
  row-gap: 15px;
  margin: 20px 0 10px;
}
dt {
  color: #536983;
  font-size: 13px;
}
dd {
  white-space: pre-wrap;
}
dd code {
  color: #164882;
  background: #eef4fc;
  padding: 3px 6px;
  border-radius: 4px;
}
.source {
  border-bottom: 1px solid #e4eaf3;
  padding-bottom: 10px;
}
.source > button {
  margin-left: -6px;
}
.turn {
  transform: rotate(90deg);
}
.evidence {
  padding: 8px 0;
  font-size: 13px;
}
.code {
  margin: 10px 0;
  background: #17283f;
  color: #f1f6ff;
  overflow: auto;
  max-height: 300px;
  border-radius: 7px;
  padding: 9px 0;
}
.code div {
  display: flex;
  line-height: 1.9;
  font:
    12.5px/1.9 ui-monospace,
    monospace;
  padding-right: 12px;
}
.code span {
  flex: none;
  width: 36px;
  text-align: center;
  color: #b6c8e4;
  user-select: none;
}
.code code {
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
.hit {
  background: #244979;
  box-shadow: inset 3px 0 #7fb7ff;
}
ol {
  padding-left: 22px;
  line-height: 1.9;
  margin-top: 4px;
}
fieldset {
  display: grid;
  min-width: 0;
  gap: 12px;
  padding: 0;
  border: 0;
  margin: 16px 0 0;
}
.range {
  display: flex;
}
label {
  display: block;
  font-weight: 550;
}
label input:not([type='checkbox']),
label textarea,
label select,
.saved {
  display: block;
  margin-top: 6px;
  font-weight: 400;
}
textarea {
  resize: vertical;
  min-height: 62px;
}
.saved {
  white-space: pre-wrap;
}
input[type='checkbox'] {
  flex: none;
  min-height: 17px;
  width: 17px;
  height: 17px;
  padding: 0;
  margin: 0;
  accent-color: #265dcc;
}
.check {
  display: flex;
  cursor: pointer;
  font-size: 13px;
  min-height: 26px;
  font-weight: 450;
}
footer {
  margin-top: 16px;
}
.buttons {
  justify-content: flex-end;
  margin-top: 14px;
}
.draft small {
  margin-right: auto;
}
.feedback {
  padding: 10px 3%;
  color: #174f95;
  background: #e9f2ff;
  text-align: center;
}
.feedback.bad {
  color: #9f2534;
  background: #ffebee;
}
.warning {
  background: #fff7e5;
  color: #824e0d;
  font-size: 13px;
  padding: 10px 12px;
  margin-top: 10px;
  border-radius: 6px;
}
.empty {
  display: grid;
  text-align: center;
  justify-items: center;
  gap: 18px;
  padding: 64px 16px;
  margin: 18px auto;
  width: 100%;
}
.empty.wide {
  grid-column: 1/-1;
}
.defect {
  margin-top: 20px;
  border-top: 1px solid #e5ebf4;
  padding-top: 14px;
}
summary {
  cursor: pointer;
  color: #536983;
  font-size: 13px;
}
dialog {
  border: 0;
  border-radius: 14px;
  width: min(435px, 95vw);
  padding: 24px;
  color: #1d314e;
}
dialog::backdrop {
  background: #14213b60;
}
dialog label,
dialog p {
  margin-top: 16px;
}
dialog p {
  color: #586b85;
}
.pick {
  max-height: 30vh;
  overflow: auto;
}
.pick label {
  margin-top: 8px;
}
:focus-visible {
  outline: 2px solid #2864c9;
  outline-offset: 2px;
}
@media (max-width: 820px) {
  .workspace {
    padding: 14px 2%;
    gap: 12px;
  }
  header {
    gap: 8px;
    padding: 10px 2%;
  }
  article {
    padding: 18px;
  }
  .actions {
    gap: 6px;
  }
  .progress,
  .row {
    padding: 12px;
  }
}
@media (max-width: 660px) {
  .workspace {
    display: flex;
    flex-direction: column;
    padding: 12px;
  }
  .workspace > * {
    width: 100%;
  }
  header select {
    max-width: 100%;
    width: 100%;
    order: 4;
  }
  aside {
    position: static;
    max-height: none;
  }
  .progress {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 8px 12px;
  }
  .progress select {
    width: auto;
    max-width: 45%;
  }
  progress {
    display: none;
  }
  nav {
    display: flex;
    overflow-x: auto;
  }
  .row {
    flex: none;
    width: auto;
    min-width: 115px;
    max-width: 190px;
  }
  .row[aria-current='true'] {
    box-shadow: inset 0 -3px 0 #2560ca;
  }
  article {
    padding: 16px;
  }
  h1 {
    font-size: 15px;
  }
  h2 {
    font-size: 17px;
  }
  .actions,
  header {
    gap: 4px;
  }
  .actions button {
    padding: 6px;
  }
  .back {
    font-size: 12px;
  }
}
</style>
