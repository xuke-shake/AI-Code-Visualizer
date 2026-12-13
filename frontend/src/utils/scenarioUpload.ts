import { zipSync } from 'fflate'

// Reuse the normal ZIP upload, validation and project indexing pipeline.
export async function prepareUpload(files: File[]) {
  if (!files.length) throw new Error('请选择 Python 文件，文件夹请先压缩为 ZIP。')
  if (files.some((file) => !file.size)) throw new Error('文件为空或无法读取，请重新选择。')
  if (files.length === 1 && /\.zip$/i.test(files[0].name)) return files[0]
  if (!files.every((file) => /\.py$/i.test(file.name))) {
    throw new Error('请拖入 Python 文件（.py）或一个项目压缩包（.zip）。')
  }
  if (files.reduce((sum, file) => sum + file.size, 0) > 50 * 1024 * 1024) {
    throw new Error('所选源码超过 50 MB，请减少文件数量。')
  }
  const entries: Record<string, Uint8Array> = Object.create(null)
  for (const file of files) {
    if (/[/\\]/.test(file.name) || entries[file.name])
      throw new Error('文件名冲突，请保留目录结构并上传 ZIP。')
    entries[file.name] = new Uint8Array(await file.arrayBuffer())
  }
  const name = files.length === 1 ? files[0].name.slice(0, -3) : 'Python 场景测试'
  return new File([zipSync(entries, { level: 0 })], name + '.zip', { type: 'application/zip' })
}
