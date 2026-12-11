export function navigationTarget(address: string): { path: string; query: URLSearchParams; address: string } {
  if (!address.startsWith('/') || address.startsWith('//') || address.includes('\\')) return { path:'/not-found',query:new URLSearchParams(),address:'/not-found' }
  const url = new URL(address, 'http://risk.local')
  const path = url.pathname === '/' ? '/dashboard' : url.pathname
  return { path, query: url.searchParams, address: path + url.search }
}
export function queryId(query: URLSearchParams, key: string): number | undefined {
  const value = query.get(key)
  if (!value || !/^[1-9]\d*$/.test(value)) return undefined
  const id = Number(value)
  return Number.isSafeInteger(id) ? id : undefined
}
