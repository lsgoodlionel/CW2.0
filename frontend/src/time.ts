// Backend naive timestamps are stored in UTC; show them in the browser's local timezone.
export function localTime(value?: string | null): string {
  if (!value) return '—'
  const stamp = /T\d{2}:\d{2}/.test(value) && !/(Z|[+-]\d{2}:\d{2})$/i.test(value) ? value + 'Z' : value
  const date = new Date(stamp)
  return Number.isNaN(date.getTime()) ? value : date.toLocaleString('zh-CN', {hour12: false})
}
