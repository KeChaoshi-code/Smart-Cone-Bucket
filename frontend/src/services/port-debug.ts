export type DebugProtocol = 'http' | 'tcp' | 'udp'
export interface DebugState {
  buffer_id: string
  running: boolean
  host: '0.0.0.0' | '127.0.0.1'
  port: number
  protocol: DebugProtocol
  capacity: number
  retained: number
  total: number
  evicted: number
  preview_bytes: number
  http_body_limit: number
  clients: number
}
export interface DebugMessage {
  id: number
  received_at: string
  protocol: DebugProtocol
  port: number
  source: string
  size: number
  content: string
  encoding: 'json' | 'text' | 'hex'
  truncated: boolean
  method?: string
  path?: string
  query?: Record<string, unknown>
  status?: number
  content_type?: string
  note?: string
  trace_id?: string
  device_code?: string
  target_device_code?: string
  deployment_id?: string
  command_id?: string
  response_content?: string
  response_encoding?: string
  response_size?: number
  response_truncated?: boolean
  duration_ms?: number
  client_kind?: 'device' | 'app' | 'web' | 'unknown'
  identity_verified?: boolean
  user_id?: number
  username?: string
  claimed_username?: string
  app_session_ref?: string
  device_type?: string
  image_id?: string
}
export interface DebugBatch { state: DebugState; messages: DebugMessage[]; cursor: number; missed: number }

export function mergeMessages(current: DebugMessage[], incoming: DebugMessage[], capacity = 500): DebugMessage[] {
  const byId = new Map(current.map(row => [row.id, row]))
  for (const row of incoming) byId.set(row.id, row)
  return [...byId.values()].sort((a, b) => a.id - b.id).slice(-capacity)
}

export function clientLabel(message: DebugMessage): string {
  return ({ device: '设备', app: 'App', web: 'Web', unknown: '未知来源' })[message.client_kind ?? 'unknown']
}

export function formatPreview(content: string | undefined): string {
  if (!content) return '（空消息体）'
  try { return JSON.stringify(JSON.parse(content), null, 2) } catch { return content }
}
