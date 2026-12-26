import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import {
  fetchDiagramApi, fetchDiagramByIdApi, fetchDiagramVersionApi, generateDiagramApi, previewDiagramMappingApi,
  saveDiagramApi, shareDiagramApi,
} from '@/api/diagram'
import { fetchDiagramVersionsApi } from '@/api/workbench'
import type { DiagramDetail, DiagramVersionSummary, GenerateDiagramPayload } from '@/types'
import { resolveNodeSource, type DiagramClickPayload } from '@/utils/diagramClick'

interface CatalogRead {
  keys: Set<string>
  ids: Set<string>
  order: number
}

interface RefreshSelection {
  diagramId: number | null
  version?: number
  canApply: () => boolean
}

function historyKey(diagram: Pick<DiagramDetail, 'id' | 'version'>): string {
  return diagram.id + ':v' + diagram.version
}

export const useDiagramStore = defineStore('diagram', () => {
  const currentDiagram = ref<DiagramDetail | null>(null)
  const editorContent = ref('')
  const selectedObject = ref<DiagramClickPayload | null>(null)
  const shareUrl = ref('')
  const loading = ref(false)
  const saving = ref(false)
  const error = ref('')
  const activeProjectId = ref<string | null>(null)
  const historyList = ref<Array<DiagramVersionSummary & { historyKey: string }>>([])
  const latestHistoryKey = ref('')
  const pendingHistoryKey = ref('')
  const draftSourceMap = ref<DiagramDetail['sourceMap']>({})
  const draftCheck = ref<'idle' | 'pending' | 'ready' | 'failed'>('idle')
  let previewRequest: AbortController | undefined
  let previewJob: Promise<void> | undefined

  function locationCount(mapping: DiagramDetail['sourceMap']): number {
    return Object.values(mapping).reduce((sum, item) => {
      if (item.unresolved || !item.filePath) return sum
      return sum + (item.sourceLocations?.length || 1)
    }, 0)
  }
  const baseLocations = computed(() => locationCount(currentDiagram.value?.sourceMap ?? {}))
  const lostLocations = computed(() => draftCheck.value === 'ready'
    ? Math.max(0, baseLocations.value - locationCount(draftSourceMap.value)) : 0)
  let requestSequence = 0
  let opening: { sequence: number; manual: boolean } | undefined
  let projectVisit = 0
  const catalogError = ref('')
  const catalogLoading = ref(false)
  let catalogRequest = 0
  // 两个入口都可能返回完整目录，按发出顺序拒绝晚到的旧快照。
  let catalogOrder = 0
  let appliedCatalog = 0
  let editorRevision = 0
  let selectionRevision = 0

  const dirty = computed(() => editorContent.value !== (currentDiagram.value?.mermaidCode ?? ''))
  const generationMetadata = computed(() => currentDiagram.value?.generationMetadata ?? null)
  const selectedHistoryKey = computed(() => currentDiagram.value ? historyKey(currentDiagram.value) : '')
  const removedId = ref<string | null>(null)
  const currentRemoved = computed(() => removedId.value !== null && currentDiagram.value?.id === removedId.value)
  const isViewingHistory = computed(() => {
    const diagram = currentDiagram.value
    return diagram !== null && historyList.value.some((item) => item.id === diagram.id && item.version > diagram.version)
  })
  const selectedNode = computed(() => selectedObject.value?.label ?? '')
  const visibleSourceMap = computed(() => {
    if (pendingHistoryKey.value) return {}
    return dirty.value ? draftSourceMap.value : currentDiagram.value?.sourceMap ?? {}
  })
  const selectedSource = computed(() =>
    resolveNodeSource(visibleSourceMap.value, selectedNode.value, selectedObject.value?.candidates),
  )

  function clearDraftEvidence(): void {
    previewRequest?.abort()
    previewRequest = undefined
    previewJob = undefined
    draftCheck.value = 'idle'
    draftSourceMap.value = {}
  }

  function applyDiagram(diagram: DiagramDetail | null, replaceEditor: boolean): void {
    clearDraftEvidence()
    currentDiagram.value = diagram
    removedId.value = null
    shareUrl.value = diagram?.shareUrl ?? ''
    if (replaceEditor) {
      selectionRevision += 1
      editorContent.value = diagram?.mermaidCode ?? ''
      selectedObject.value = null
      editorRevision += 1
    }
  }

  function beginCatalogRead(): CatalogRead {
    const keys = new Set(historyList.value.map((item) => item.historyKey))
    if (currentDiagram.value) keys.add(historyKey(currentDiagram.value))
    const ids = new Set(historyList.value.map(item => item.id))
    if (currentDiagram.value) ids.add(currentDiagram.value.id)
    return { keys, ids, order: ++catalogOrder }
  }

  // 目录快照与图表详情是两次请求。后发的完整目录确认目标消失时，
  // 旧详情不能替换画布，保存结果也不能清除已删除标记。
  function removedSince(id: string, read: CatalogRead): boolean {
    return read.order < appliedCatalog && !historyList.value.some((entry) => entry.id === id)
  }

  function recordLatest(diagram: DiagramDetail, before: CatalogRead): void {
    if (before.order < appliedCatalog) return
    const { id, title, type, version, updatedAt } = diagram
    const summary = { id, title, type, version, savedAt: updatedAt, historyKey: historyKey(diagram) }
    if (diagram.versions?.length) {
      mergeCatalog(diagram.versions, before)
      if (historyList.value.some((item) => item.historyKey === summary.historyKey)) return
    }
    historyList.value = [summary, ...historyList.value.filter((item) => item.historyKey !== summary.historyKey)]
    latestHistoryKey.value = summary.historyKey
  }

  function mergeCatalog(versions: DiagramVersionSummary[], read: CatalogRead): void {
    if (read.order < appliedCatalog) return
    appliedCatalog = read.order
    const before = read.keys
    // 目录是完整快照。只补回请求发出后新收到的版本，不能把已删除的图重新加入。
    const entries = versions.map((item) => ({ ...item, historyKey: historyKey(item) }))
    const incoming = new Set(entries.map((item) => item.historyKey))
    const present = new Set(entries.map(item => item.id))
    // 新生成的图可以先于目录返回。已有图的所有版本都消失时，迟到的保存版本也不能复活该图。
    const added = historyList.value.filter((item) => !before.has(item.historyKey) && !incoming.has(item.historyKey)
      && (!read.ids.has(item.id) || present.has(item.id)))
    if (added.length) {
      // 保留服务端的图表顺序，同一张图的新版本排在它的历史版本前。
      const order = new Map(entries.map((item, index) => [item.id, index]))
      entries.push(...added)
      entries.sort((a, b) => a.id === b.id ? b.version - a.version : (order.get(a.id) ?? -1) - (order.get(b.id) ?? -1))
    }
    historyList.value = entries
    latestHistoryKey.value = entries[0]?.historyKey ?? ''
    const current = currentDiagram.value
    if (current && read.ids.has(current.id)) {
      removedId.value = entries.some((entry) => entry.id === current.id) ? null : current.id
      if (currentRemoved.value) shareUrl.value = ''
    }
  }

  async function loadHistoryCatalog(projectId: string): Promise<void> {
    if (activeProjectId.value !== projectId) return
    const visit = projectVisit
    const sequence = ++catalogRequest
    const before = beginCatalogRead()
    const isActive = () => visit === projectVisit && sequence === catalogRequest && activeProjectId.value === projectId
    catalogLoading.value = true
    try {
      const versions = await fetchDiagramVersionsApi(projectId)
      if (!isActive()) return
      mergeCatalog(versions, before)
      catalogError.value = ''
    } catch {
      if (isActive() && before.order >= appliedCatalog) catalogError.value = '历史图表列表加载失败'
    } finally {
      if (isActive()) catalogLoading.value = false
    }
  }

  function isCurrent(projectId: string, sequence: number): boolean {
    return activeProjectId.value === projectId && requestSequence === sequence
  }

  function dispose(): void {
    requestSequence += 1
    opening = undefined
    projectVisit += 1
    activeProjectId.value = null
    applyDiagram(null, true)
    historyList.value = []
    catalogLoading.value = false
    catalogError.value = ''
    latestHistoryKey.value = ''
    pendingHistoryKey.value = ''
    error.value = ''
    loading.value = false
    saving.value = false
  }

  function resetForProject(projectId: string): void {
    dispose()
    activeProjectId.value = projectId
  }

  async function fetchDiagram(projectId: string, selection?: RefreshSelection): Promise<void> {
    if (selection && !selection.canApply()) return
    if (activeProjectId.value !== projectId) resetForProject(projectId)
    if (pendingHistoryKey.value || saving.value || (opening?.manual && opening.sequence === requestSequence)) return
    const sequence = ++requestSequence
    const canApply = () => isCurrent(projectId, sequence) && (!selection || selection.canApply())
    loading.value = true
    error.value = ''
    try {
      const before = beginCatalogRead()
      const keepHistory = isViewingHistory.value
      const latest = await fetchDiagramApi(projectId)
      if (!canApply()) return
      if (latest) recordLatest(latest, before)
      else mergeCatalog([], before)

      let data = latest
      const diagramId = selection?.diagramId
      if (diagramId != null) {
        const version = selection?.version
        const matches = (diagram: DiagramDetail | null) => diagram?.projectId === projectId
          && diagram.id === String(diagramId) && (version === undefined || diagram.version === version)
        if (!matches(data)) {
          data = version === undefined
            ? await fetchDiagramByIdApi(diagramId)
            : await fetchDiagramVersionApi(projectId, String(diagramId), version)
          if (!canApply()) return
          if (!matches(data)) throw new Error('返回的图表版本与所选版本不一致')
        }
      } else if (keepHistory) {
        return
      }

      if (before.order < appliedCatalog && selection?.version === undefined) {
        // 同步期间可能重试了完整目录。未指定历史版本时，以新目录确认的目标为准。
        const newest = () => diagramId == null ? historyList.value[0]
          : historyList.value.find((item) => item.id === String(diagramId))
        const target = newest()
        if (!target) return
        if (!data || historyKey(data) !== target.historyKey) {
          data = await fetchDiagramVersionApi(projectId, target.id, target.version)
          if (!canApply() || newest()?.historyKey !== target.historyKey) return
          if (data.projectId !== projectId || historyKey(data) !== target.historyKey) {
            throw new Error('返回的图表版本与最新目录不一致')
          }
        }
      }
      if (before.order < appliedCatalog && (!data || removedSince(data.id, before))) return
      // Refresh staleness without changing the base or source mapping of a draft.
      if (dirty.value) {
        if (data && currentDiagram.value && selectedHistoryKey.value === historyKey(data)) {
          currentDiagram.value.outdated = data.outdated
        }
        return
      }
      if (data && selectedHistoryKey.value === historyKey(data)) {
        currentDiagram.value = data
      } else {
        applyDiagram(data, true)
      }
    } catch (cause) {
      if (!canApply()) return
      error.value = cause instanceof Error ? cause.message : '图表加载失败'
      throw cause
    } finally {
      if (isCurrent(projectId, sequence)) loading.value = false
    }
  }

  function cancelOpenDiagram(): void {
    if (opening?.sequence !== requestSequence) return
    requestSequence += 1
    opening = undefined
    loading.value = false
  }

  async function openDiagram(
    projectId: string,
    diagramId: number | null,
    canApply: () => boolean = () => true,
    version?: number,
    options: { manual?: boolean; discardDraft?: boolean } = {},
  ): Promise<boolean> {
    if (!canApply()) return false
    if (activeProjectId.value !== projectId) resetForProject(projectId)
    if (saving.value || (pendingHistoryKey.value && !options.manual)) return false
    if (diagramId !== null && String(diagramId) === removedId.value) {
      error.value = '所选图表已被删除'
      return false
    }
    if (options.manual && diagramId !== null && version !== undefined && selectedHistoryKey.value === diagramId + ':v' + version) {
      requestSequence += 1
      opening = undefined
      pendingHistoryKey.value = ''
      loading.value = false
      error.value = ''
      return true
    }
    if (dirty.value && !options.discardDraft) return false
    const sequence = ++requestSequence
    opening = { sequence, manual: options.manual === true }
    if (options.manual) pendingHistoryKey.value = ''
    const revisionAtRequest = editorRevision
    loading.value = true
    error.value = ''
    try {
      const before = beginCatalogRead()
      const latest = diagramId === null ? await fetchDiagramApi(projectId) : await fetchDiagramByIdApi(diagramId)
      if (!isCurrent(projectId, sequence) || !canApply() || editorRevision !== revisionAtRequest) return false
      if (diagramId === null && !latest) {
        if (before.order < appliedCatalog) return false
        applyDiagram(null, true)
        return true
      }
      if (!latest || latest.projectId !== projectId || (diagramId !== null && latest.id !== String(diagramId))) {
        throw new Error('返回的图表与请求的项目或编号不一致')
      }
      const currentTarget = () => {
        if (version !== undefined || before.order >= appliedCatalog) return undefined
        return diagramId === null ? historyList.value[0] : historyList.value.find(item => item.id === latest.id)
      }
      const target = currentTarget()
      const targetId = target?.id ?? latest.id
      const targetVersion = version ?? target?.version ?? latest.version
      const diagram = latest.id === targetId && latest.version === targetVersion
        ? latest : await fetchDiagramVersionApi(projectId, targetId, targetVersion)
      if (!isCurrent(projectId, sequence) || !canApply() || editorRevision !== revisionAtRequest) return false
      if (diagram.projectId !== projectId || diagram.id !== targetId || diagram.version !== targetVersion) {
        throw new Error('返回的图表版本与任务结果不一致')
      }
      const newest = currentTarget()
      if (newest && historyKey(newest) !== historyKey(diagram)) return false
      if (!options.manual && (diagram.outdated || latest.outdated)) return false
      if (removedSince(diagram.id, before)) {
        error.value = '所选图表已被删除'
        return false
      }
      recordLatest(latest, before)
      applyDiagram(diagram, true)
      return true
    } catch (cause) {
      if (!isCurrent(projectId, sequence) || !canApply()) return false
      error.value = cause instanceof Error ? cause.message : '图表加载失败'
      throw cause
    } finally {
      if (opening?.sequence === sequence) opening = undefined
      if (isCurrent(projectId, sequence)) loading.value = false
    }
  }

  async function selectHistoryVersion(key: string, discardDraft = false): Promise<boolean> {
    const entry = historyList.value.find((item) => item.historyKey === key)
    const projectId = activeProjectId.value
    const changingVersion = key !== selectedHistoryKey.value
    if (!entry || !projectId || (!changingVersion && !pendingHistoryKey.value)) return false
    if (changingVersion && dirty.value && !discardDraft) return false

    const sequence = ++requestSequence
    pendingHistoryKey.value = key
    error.value = ''
    loading.value = false
    try {
      const before = beginCatalogRead()
      const diagram = await fetchDiagramVersionApi(projectId, entry.id, entry.version)
      if (!isCurrent(projectId, sequence)) return false
      if (diagram.projectId !== projectId || historyKey(diagram) !== key) throw new Error('返回的图表版本与所选版本不一致')
      if (removedSince(entry.id, before)) throw new Error('所选图表已被删除')
      if (key !== selectedHistoryKey.value) applyDiagram(diagram, true)
      return true
    } catch (cause) {
      if (isCurrent(projectId, sequence)) error.value = cause instanceof Error ? cause.message : '图表版本加载失败'
      return false
    } finally {
      if (isCurrent(projectId, sequence)) pendingHistoryKey.value = ''
    }
  }

  async function generateDiagram(projectId: string, payload: GenerateDiagramPayload): Promise<void> {
    if (activeProjectId.value !== projectId) resetForProject(projectId)
    if (dirty.value || pendingHistoryKey.value || saving.value) {
      const failure = new Error('当前图表有未保存编辑或正在切换版本，请完成后再生成')
      error.value = failure.message
      throw failure
    }
    const sequence = ++requestSequence
    const revisionAtRequest = editorRevision
    loading.value = true
    error.value = ''
    try {
      const before = beginCatalogRead()
      const data = await generateDiagramApi(projectId, payload)
      if (!isCurrent(projectId, sequence)) return
      recordLatest(data, before)
      if (editorRevision !== revisionAtRequest && currentDiagram.value) {
        error.value = '生成结果已返回，当前仍保留请求前图表的草稿'
        return
      }
      applyDiagram(data, editorRevision === revisionAtRequest)
    } catch (cause) {
      if (!isCurrent(projectId, sequence)) return
      error.value = cause instanceof Error ? cause.message : '图表生成失败'
      throw cause
    } finally {
      if (isCurrent(projectId, sequence)) loading.value = false
    }
  }

  async function saveDiagram(
    projectId: string,
    rename?: Pick<DiagramVersionSummary, 'id' | 'version' | 'title'>,
  ): Promise<DiagramDetail | null> {
    const diagram = rename ?? currentDiagram.value
    if (!diagram || activeProjectId.value !== projectId || diagram.id === removedId.value
      || (rename ? dirty.value : isViewingHistory.value)
      || pendingHistoryKey.value || loading.value || saving.value) {
      const failure = new Error(currentRemoved.value ? '原图已被删除' : isViewingHistory.value ? '历史版本为只读' : '当前没有可保存的图表')
      error.value = failure.message
      throw failure
    }
    const visit = projectVisit
    const selectionAtRequest = selectionRevision
    const sameSelection = () => projectVisit === visit && selectionRevision === selectionAtRequest
    const revisionAtRequest = editorRevision
    const contentAtRequest = editorContent.value
    saving.value = true
    error.value = ''
    try {
      const before = beginCatalogRead()
      const saved = await saveDiagramApi(projectId, diagram.id, rename
        ? { title: rename.title, version: rename.version }
        : { mermaidCode: contentAtRequest, type: currentDiagram.value?.type, version: diagram.version })
      // A history selection can supersede the canvas, but the saved version
      // still belongs in the catalog while this project visit is active.
      if (projectVisit !== visit) return null
      if (saved.projectId !== projectId || saved.id !== diagram.id) throw new Error('返回的保存结果与当前图表不一致')
      if (removedSince(saved.id, before) || saved.id === removedId.value) {
        throw new Error('原图已被删除，已保留当前内容')
      }
      // 保存返回的是单个已写入的版本。只合入这个版本，不用旧请求的目录覆盖新目录。
      const latest = historyList.value.find((item) => item.historyKey === latestHistoryKey.value)
      if (!latest || (latest.id === saved.id && saved.version >= latest.version)) {
        recordLatest({ ...saved, versions: undefined }, { ...before, order: Math.max(appliedCatalog, before.order) })
      } else if (!historyList.value.some((item) => item.historyKey === historyKey(saved))) {
        const older = historyList.value.findIndex((item) => item.id === saved.id && item.version < saved.version)
        historyList.value.splice(older < 0 ? historyList.value.length : older, 0, {
          id: saved.id, title: saved.title, type: saved.type, version: saved.version,
          savedAt: saved.updatedAt, historyKey: historyKey(saved),
        })
      }
      if (!sameSelection()) return null
      if (rename) {
        // Updating a different diagram must not replace the canvas or an older snapshot.
        if (selectedHistoryKey.value === historyKey(rename)) currentDiagram.value = saved
        return saved
      }
      const newVersion = historyKey(saved) !== selectedHistoryKey.value
      applyDiagram(saved, editorRevision === revisionAtRequest && newVersion)
      return saved
    } catch (cause) {
      // 改名属于当前项目的图表目录，切换画布后仍要通知原图的改名结果。
      if (rename ? projectVisit !== visit : !sameSelection()) return null
      error.value = cause instanceof Error ? cause.message : '图表保存失败'
      throw cause
    } finally {
      if (projectVisit === visit) saving.value = false
    }
  }

  function setEditorContent(value: string): void {
    if (currentRemoved.value || (isViewingHistory.value && !dirty.value) || pendingHistoryKey.value || value === editorContent.value) return
    editorRevision += 1
    clearDraftEvidence()
    editorContent.value = value
  }

  async function validateDraftMapping(code: string): Promise<void> {
    const diagram = currentDiagram.value
    if (!diagram || code !== editorContent.value || !dirty.value || pendingHistoryKey.value
      || !baseLocations.value || draftCheck.value === 'ready') return
    if (previewJob) return previewJob

    const request = new AbortController()
    previewRequest = request
    draftCheck.value = 'pending'
    const revision = editorRevision
    const isCurrentDraft = () => previewRequest === request && revision === editorRevision
      && selectedHistoryKey.value === historyKey(diagram) && editorContent.value === code
    previewJob = (async () => {
      try {
        const mapping = await previewDiagramMappingApi(diagram.id, diagram.version, code, request.signal)
        if (!isCurrentDraft()) return
        draftSourceMap.value = mapping
        draftCheck.value = 'ready'
      } catch {
        if (isCurrentDraft()) draftCheck.value = 'failed'
      }
    })()
    await previewJob
    if (previewRequest === request) {
      previewRequest = undefined
      previewJob = undefined
    }
  }

  function selectObject(payload: DiagramClickPayload): void {
    if (!pendingHistoryKey.value) selectedObject.value = payload
  }

  async function share(projectId: string): Promise<string> {
    const diagram = currentDiagram.value
    if (!diagram || activeProjectId.value !== projectId || currentRemoved.value || isViewingHistory.value || pendingHistoryKey.value) return ''
    const sequence = requestSequence
    try {
      const result = await shareDiagramApi(projectId, diagram.id)
      if (!isCurrent(projectId, sequence)) return ''
      shareUrl.value = result.shareUrl
      return result.shareUrl
    } catch (cause) {
      if (isCurrent(projectId, sequence)) error.value = cause instanceof Error ? cause.message : '分享失败'
      throw cause
    }
  }

  return {
    currentDiagram, editorContent, selectedObject, selectedNode, selectedSource, visibleSourceMap, shareUrl,
    loading, saving, error, dirty, generationMetadata, historyList, latestHistoryKey, pendingHistoryKey,
    catalogLoading, catalogError, currentRemoved,
    activeProjectId, selectedHistoryKey, isViewingHistory, resetForProject, dispose, reset: dispose, fetchDiagram, loadHistoryCatalog,
    refreshDiagram: fetchDiagram, openDiagram, cancelOpenDiagram, selectHistoryVersion, generateDiagram, saveDiagram,
    setEditorContent, validateDraftMapping, draftCheck, baseLocations, lostLocations, selectObject, share,
  }
})

