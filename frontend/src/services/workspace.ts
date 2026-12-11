export function workspaceSection(path: string): string {
  if (path === '/device-bindings') return '/devices'
  if (path === '/port-debug') return '/gateway-console'
  return path
}
