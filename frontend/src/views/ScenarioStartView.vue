<script setup lang="ts">
import { onMounted, ref, onBeforeUnmount } from 'vue'
import { useRouter } from 'vue-router'
import {
  ArrowLeft,
  ChevronRight,
  FolderOpen,
  FileUp,
  LoaderCircle,
  ListChecks,
} from 'lucide-vue-next'
import { createScenarioProject, type Sample } from '@/api/scenarios'
import { fetchProjectsApi } from '@/api/project'
import type { ProjectItem } from '@/types'

const router = useRouter()
const picker = ref<HTMLInputElement>()
const hover = ref(false)
const loading = ref(false)
const error = ref('')
const projects = ref<ProjectItem[]>([])
const recentError = ref(false)
let mounted = true
onBeforeUnmount(() => {
  mounted = false
})
onMounted(async () => {
  try {
    const page = await fetchProjectsApi({ page: 1, pageSize: 50 })
    projects.value = page.list.filter((p) => p.status === 'ready')
  } catch {
    recentError.value = true
  }
})

async function start(input: Sample | File[]) {
  if (loading.value) return
  loading.value = true
  error.value = ''
  try {
    const id = await createScenarioProject(input)
    if (mounted)
      await router.push({
        path: '/workspace/' + id + '/scenarios',
        query: { start: '1', from: 'test' },
      })
  } catch (cause) {
    error.value = cause instanceof Error ? cause.message : '无法解析文件，请重试。'
  } finally {
    loading.value = false
  }
}

function drop(event: DragEvent) {
  hover.value = false
  start(Array.from(event.dataTransfer?.files ?? []))
}
function pick(event: Event) {
  const el = event.target as HTMLInputElement
  if (el.files?.length) start(Array.from(el.files))
  el.value = ''
}
function resume(event: Event) {
  const id = (event.target as HTMLSelectElement).value
  if (id) router.push({ path: '/workspace/' + id + '/scenarios', query: { from: 'test' } })
}
</script>
<template>
  <main class="start" @dragover.prevent @drop.prevent="drop">
    <header>
      <button @click="router.push('/projects')"><ArrowLeft :size="17" />项目</button>
      <strong><ListChecks :size="19" />测试场景</strong>
    </header>
    <section>
      <h1>从代码生成测试场景</h1>
      <p>自动找出正常和失败路径，逐条核对后即可导出。</p>
      <input ref="picker" hidden type="file" accept=".py,.zip" multiple @change="pick" />
      <button
        class="zone"
        :class="{ hover }"
        :disabled="loading"
        @click="picker?.click()"
        @dragover.prevent="hover = true"
        @dragleave="hover = false"
        @drop.stop.prevent="drop"
      >
        <span class="icon"
          ><LoaderCircle v-if="loading" class="spin" :size="30" /><FileUp v-else :size="30"
        /></span>
        <b>{{
          loading
            ? '正在导入并解析代码…'
            : hover
              ? '松开文件，开始生成'
              : '把 Python 文件或 ZIP 拖到这里'
        }}</b>
        <span v-if="!loading" class="browse">选择文件</span>
        <small>支持多个 .py 文件或一个 .zip 项目</small>
      </button>
      <p v-if="error" role="alert">{{ error }}</p>
      <p class="hint">上传后自动创建项目，用本地规则分析第一个函数。不会执行你的代码。</p>
      <div class="samples">
        没有文件？
        <button :disabled="loading" @click="start('login')">
          试试登录示例<ChevronRight :size="14" />
        </button>
        <button :disabled="loading" @click="start('business')">
          六个业务示例<ChevronRight :size="14" />
        </button>
      </div>
      <label v-if="projects.length"
        ><FolderOpen :size="18" />继续已有项目
        <select :disabled="loading" aria-label="继续已有项目" @change="resume">
          <option value="">选择已解析的项目</option>
          <option v-for="item in projects" :key="item.id" :value="item.id">
            {{ item.name }} · #{{ item.id }}
          </option>
        </select>
      </label>
      <p v-if="recentError">暂时无法读取已有项目，请从项目工作台进入。</p>
    </section>
  </main>
</template>
<style scoped>
.start {
  height: 100%;
  overflow: auto;
  background: #f6f8fc;
  color: #172d4c;
  font:
    14px/1.55 system-ui,
    sans-serif;
}
header,
button,
header strong,
.samples,
label,
.icon {
  display: flex;
  align-items: center;
  gap: 8px;
}
header {
  height: 60px;
  gap: 22px;
  background: white;
  border-bottom: 1px solid #dde4ef;
  padding: 0 4%;
}
header strong {
  font-size: 16px;
}
header strong svg {
  color: #2260ca;
}
button {
  color: #2357ad;
  background: none;
  font-weight: 550;
  padding: 6px 0;
}
button:hover {
  color: #0b398d;
}
button:disabled {
  opacity: 0.65;
  cursor: wait;
}
header button {
  color: #52647b;
}
section {
  margin: clamp(32px, 9vh, 110px) auto 40px;
  width: min(580px, 90%);
  text-align: center;
}
h1 {
  margin: 0;
  font-size: clamp(23px, 4vw, 30px);
  letter-spacing: -0.6px;
}
p {
  color: #586a84;
  margin: 8px 0;
}
.zone {
  margin: 28px 0 14px;
  width: 100%;
  min-height: 262px;
  border-radius: 18px;
  background: white;
  border: 2px dashed #adc4e8;
  flex-direction: column;
  justify-content: center;
  color: #1d3557;
  gap: 12px;
  padding: 22px;
}
.zone > * {
  pointer-events: none;
}
.zone:hover,
.zone.hover {
  background: #edf4ff;
  border-color: #2664d6;
}
.icon {
  width: 56px;
  height: 56px;
  justify-content: center;
  border-radius: 17px;
  background: #eaf2ff;
  color: #2662c7;
}
.zone b {
  font-size: 17px;
}
.browse {
  background: #245ecb;
  color: white;
  border-radius: 8px;
  padding: 9px 26px;
}
small,
.hint {
  font-weight: 400;
  font-size: 13px;
  color: #5b6e89;
}
.samples {
  flex-wrap: wrap;
  justify-content: center;
  gap: 5px 16px;
  color: #5d7088;
  margin: 16px 0 24px;
}
.samples button {
  gap: 1px;
}
label {
  border-top: 1px solid #dce3ee;
  padding-top: 22px;
  font-weight: 550;
  flex-wrap: wrap;
}
select {
  flex: 1;
  min-width: 150px;
  color: #445771;
  font-weight: 400;
  height: 40px;
  background: white;
  border: 1px solid #d3dcea;
  border-radius: 8px;
  margin-left: 6px;
}
[role='alert'] {
  color: #ac2835;
}
.spin {
  animation: rotate 1s linear infinite;
}
@keyframes rotate {
  to {
    transform: rotate(360deg);
  }
}
</style>
