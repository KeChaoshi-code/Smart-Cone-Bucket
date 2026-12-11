// Preserve PostgreSQL microseconds: Date.parse alone truncates to milliseconds.
export function timestampOrder(value: string | null | undefined): number {
  if (!value) return -Infinity
  const millis = Date.parse(value)
  if (!Number.isFinite(millis)) return -Infinity
  const fraction = value.match(/\.(\d+)(?:Z|[+-]\d{2}:?\d{2})$/)?.[1] ?? ''
  return millis * 1000 + Number(fraction.padEnd(6, '0').slice(3, 6))
}
export function acceptsRecord(old: { revision?: number; updated_at?: string } | undefined, next: { revision?: number; updated_at?: string }): boolean {
  if (!old) return true
  if (Number.isSafeInteger(old.revision) && Number.isSafeInteger(next.revision)) return next.revision! >= old.revision!
  return timestampOrder(next.updated_at) >= timestampOrder(old.updated_at)
}
export function mergeRecords<T extends { id: number; revision?: number; updated_at?: string }>(snapshot: T[], current: readonly T[]): T[] {
  const old = new Map(current.map(item => [item.id, item]))
  return snapshot.map(item => { const previous = old.get(item.id); return previous && !acceptsRecord(previous, item) ? previous : item })
}
