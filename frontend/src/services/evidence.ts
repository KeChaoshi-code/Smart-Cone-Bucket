import { accessToken, clearSession } from './auth'

export async function evidenceBlob(eventId: number, recordId: number, signal: AbortSignal): Promise<Blob> {
  const token = accessToken()
  const response = await fetch(`/api/v1/events/${eventId}/evidence/${recordId}.jpg`, {
    signal, headers: {Authorization: `Bearer ${token}`}, cache: 'no-store',
  })
  if (accessToken() !== token) throw new Error('会话已变化，请重新打开图片')
  if (response.status === 401) clearSession()
  if (!response.ok) throw new Error(`图片读取失败（${response.status}）`)
  const blob = await response.blob()
  if (signal.aborted || accessToken() !== token) throw new Error('图片请求已失效')
  return blob
}
