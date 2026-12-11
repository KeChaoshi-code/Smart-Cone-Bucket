export const taskLabels: Record<string, string> = {
  created: '已创建', checking: '自检中', deploying: '布设中', deployed: '已布设',
  return_requested: '已申请回收', returning: '回收中', completed: '已完成',
  rejected: '已拒绝', paused: '已暂停', aborted: '已中止', failed: '失败',
}
export function taskActions(status: string): string[] {
  if (status === 'created') return ['start', 'abort']
  if (status === 'checking') return ['abort']
  if (status === 'deployed' || status === 'paused') return ['request-return']
  return []
}
