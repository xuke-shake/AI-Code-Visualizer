import { computed, ref } from 'vue'
import { defineStore } from 'pinia'
import {
  fetchDiagramApi, fetchDiagramByIdApi, fetchDiagramVersionApi, generateDiagramApi, previewDiagramMappingApi,
  saveDiagramApi, shareDiagramApi,
} from '@/api/diagram'
import { fetchDiagramVersionsApi } from '@/api/workbench'
import type { DiagramDetail, DiagramVersionSummary, GenerateDiagramPayload } from '@/types'
import { resolveNodeSource, type DiagramClickPayload } from '@/utils/diagramClick'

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
  let previewRequest: AbortController | undefined
  let requestSequence = 0
  let opening: { sequence: number; manual: boolean } | undefined
  let projectVisit = 0
  let catalogRequest = 0
  let editorRevision = 0
  let selectionRevision = 0

  const dirty = computed(() => editorContent.value !== (currentDiagram.value?.mermaidCode ?? ''))
  const generationMetadata = computed(() => currentDiagram.value?.generationMetadata ?? null)
  const selectedHistoryKey = computed(() => currentDiagram.value ? historyKey(currentDiagram.value) : '')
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
    draftSourceMap.value = {}
  }

  function applyDiagram(diagram: DiagramDetail | null, replaceEditor: boolean): void {
    clearDraftEvidence()
    currentDiagram.value = diagram
    shareUrl.value = diagram?.shareUrl ?? ''
    if (replaceEditor) {
      selectionRevision += 1
      editorContent.value = diagram?.mermaidCode ?? ''
      selectedObject.value = null
      editorRevision += 1
    }
  }

  function recordLatest(diagram: DiagramDetail): void {
    catalogRequest += 1
    const { id, title, type, version, updatedAt } = diagram
    const summary = { id, title, type, version, savedAt: updatedAt, historyKey: historyKey(diagram) }
    if (diagram.versions?.length) {
      mergeCatalog(diagram.versions)
      if (historyList.value.some((item) => item.historyKey === summary.historyKey)) return
    }
    historyList.value = [summary, ...historyList.value.filter((item) => item.historyKey !== summary.historyKey)]
    latestHistoryKey.value = summary.historyKey
  }

  function mergeCatalog(versions: DiagramVersionSummary[]): void {
    if (!versions.length) return
    const entries = versions.map((item) => ({ ...item, historyKey: historyKey(item) }))
    const incoming = new Set(entries.map((item) => item.historyKey))
    historyList.value = [...entries, ...historyList.value.filter((item) => !incoming.has(item.historyKey))]
    latestHistoryKey.value = entries[0].historyKey
  }

  async function loadHistoryCatalog(projectId: string): Promise<void> {
    const visit = projectVisit
    const sequence = ++catalogRequest
    try {
      const versions = await fetchDiagramVersionsApi(projectId)
      if (visit === projectVisit && sequence === catalogRequest && activeProjectId.value === projectId) {
        mergeCatalog(versions)
      }
    } catch {
      // Latest/detail responses can still supply the catalog.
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
      const latest = await fetchDiagramApi(projectId)
      if (!canApply()) return
      const keepHistory = isViewingHistory.value
      if (latest) recordLatest(latest)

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
      const latest = diagramId === null ? await fetchDiagramApi(projectId) : await fetchDiagramByIdApi(diagramId)
      if (!isCurrent(projectId, sequence) || !canApply() || editorRevision !== revisionAtRequest) return false
      if (diagramId === null && !latest) {
        applyDiagram(null, true)
        return true
      }
      if (!latest || latest.projectId !== projectId || (diagramId !== null && latest.id !== String(diagramId))) {
        throw new Error('返回的图表与请求的项目或编号不一致')
      }
      const diagram = !version || latest.version === version
        ? latest : await fetchDiagramVersionApi(projectId, latest.id, version)
      if (!isCurrent(projectId, sequence) || !canApply() || editorRevision !== revisionAtRequest) return false
      if (diagram.projectId !== projectId || diagram.id !== latest.id || (version && diagram.version !== version)) {
        throw new Error('返回的图表版本与任务结果不一致')
      }
      recordLatest(latest)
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
      const diagram = await fetchDiagramVersionApi(projectId, entry.id, entry.version)
      if (!isCurrent(projectId, sequence)) return false
      if (diagram.projectId !== projectId || historyKey(diagram) !== key) throw new Error('返回的图表版本与所选版本不一致')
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
      const data = await generateDiagramApi(projectId, payload)
      if (!isCurrent(projectId, sequence)) return
      recordLatest(data)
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

  async function saveDiagram(projectId: string): Promise<DiagramDetail | null> {
    const diagram = currentDiagram.value
    if (!diagram || activeProjectId.value !== projectId || isViewingHistory.value || pendingHistoryKey.value || loading.value || saving.value) {
      const failure = new Error(isViewingHistory.value ? '历史版本为只读' : '当前没有可保存的图表')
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
      const saved = await saveDiagramApi(projectId, diagram.id, {
        mermaidCode: contentAtRequest, type: diagram.type, version: diagram.version,
      })
      // A history selection can supersede the canvas, but the saved version
      // still belongs in the catalog while this project visit is active.
      if (projectVisit !== visit) return null
      if (saved.projectId !== projectId || saved.id !== diagram.id) throw new Error('返回的保存结果与当前图表不一致')
      const latest = historyList.value.find((item) => item.historyKey === latestHistoryKey.value)
      if (!latest || (latest.id === saved.id && saved.version >= latest.version)) {
        recordLatest(saved)
      } else if (!historyList.value.some((item) => item.historyKey === historyKey(saved))) {
        historyList.value.push({
          id: saved.id, title: saved.title, type: saved.type, version: saved.version,
          savedAt: saved.updatedAt, historyKey: historyKey(saved),
        })
      }
      if (!sameSelection()) return null
      const newVersion = historyKey(saved) !== selectedHistoryKey.value
      applyDiagram(saved, editorRevision === revisionAtRequest && newVersion)
      return saved
    } catch (cause) {
      if (!sameSelection()) return null
      error.value = cause instanceof Error ? cause.message : '图表保存失败'
      throw cause
    } finally {
      if (projectVisit === visit) saving.value = false
    }
  }

  function setEditorContent(value: string): void {
    if (isViewingHistory.value || pendingHistoryKey.value || value === editorContent.value) return
    editorRevision += 1
    clearDraftEvidence()
    editorContent.value = value
  }

  async function validateDraftMapping(code: string): Promise<void> {
    const diagram = currentDiagram.value
    if (!diagram || code !== editorContent.value || !dirty.value || pendingHistoryKey.value
      || !Object.values(diagram.sourceMap).some((item) => !item.unresolved && item.filePath)) return

    clearDraftEvidence()
    const request = new AbortController()
    previewRequest = request
    const revision = editorRevision
    try {
      const mapping = await previewDiagramMappingApi(diagram.id, diagram.version, code, request.signal)
      if (previewRequest === request && revision === editorRevision && diagram === currentDiagram.value) {
        draftSourceMap.value = mapping
      }
    } catch {
      // A failed, cancelled or stale verification leaves the draft's objects unconfirmed.
    }
  }

  function selectObject(payload: DiagramClickPayload): void {
    if (!pendingHistoryKey.value) selectedObject.value = payload
  }

  async function share(projectId: string): Promise<string> {
    const diagram = currentDiagram.value
    if (!diagram || activeProjectId.value !== projectId || isViewingHistory.value || pendingHistoryKey.value) return ''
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
    activeProjectId, selectedHistoryKey, isViewingHistory, resetForProject, dispose, reset: dispose, fetchDiagram, loadHistoryCatalog,
    refreshDiagram: fetchDiagram, openDiagram, cancelOpenDiagram, selectHistoryVersion, generateDiagram, saveDiagram,
    setEditorContent, validateDraftMapping, selectObject, share,
  }
})

