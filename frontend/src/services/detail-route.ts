export function detailRoute(path: string): { section: '/devices' | '/events' | '/cone-operations' | '/triangle-tasks'; id: number } | undefined {
  const match = /^\/(devices|events|cone-operations|triangle-tasks)\/([1-9]\d*)$/.exec(path)
  if (!match) return undefined
  const id = Number(match[2])
  if (!Number.isSafeInteger(id)) return undefined
  return { section: `/${match[1]}` as '/devices' | '/events' | '/cone-operations' | '/triangle-tasks', id }
}
