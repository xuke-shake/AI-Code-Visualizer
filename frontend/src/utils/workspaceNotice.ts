// Keep both outcomes regardless of which asynchronous callback finishes first.
export function projectNotice(rendered: string): string {
  return rendered ? '项目加载完成 · ' + rendered : '项目加载完成'
}
