export interface RealtimeMessage { type: string; timestamp: string; data: Record<string, unknown>; sequence?: number; stream_id?: string }
export class RealtimeConnection {
  private socket: WebSocket | null = null
  private timer: ReturnType<typeof setTimeout> | undefined
  private heartbeat: ReturnType<typeof setInterval> | undefined
  private timeout: ReturnType<typeof setTimeout> | undefined
  private token: string | null = null
  private failures = 0
  private sequence = 0
  private stream = ''
  private generation = 0
  private url: () => string
  private message: (value: RealtimeMessage) => void
  private ready: () => void
  private status: (value: string) => void
  private invalidAuth: () => void
  constructor(url: () => string, message: (value: RealtimeMessage) => void, ready: () => void, status: (value: string) => void, invalidAuth: () => void) {
    this.url = url; this.message = message; this.ready = ready; this.status = status; this.invalidAuth = invalidAuth
  }
  connect(token: string) {
    if (this.token === token && (this.socket || this.timer)) return
    this.stop(); this.token = token; this.open()
  }
  private open() {
    if (!this.token) return
    const generation = this.generation
    this.status('connecting')
    let socket: WebSocket
    try { socket = new WebSocket(this.url()) }
    catch { this.retry(); return }
    this.socket = socket
    let authenticated = false
    this.timeout = setTimeout(() => socket.close(), 8000)
    socket.onopen = () => { if (this.socket === socket && this.token) socket.send(JSON.stringify({ type: 'authenticate', token: this.token })) }
    socket.onmessage = event => {
      if (this.socket !== socket || generation !== this.generation) return
      let value: RealtimeMessage
      try { value = JSON.parse(event.data) } catch { socket.close(); return }
      if (!value || typeof value.type !== 'string' || typeof value.timestamp !== 'string' || !value.data || typeof value.data !== 'object' || Array.isArray(value.data)) { socket.close(); return }
      if (value.type === 'ready') {
        if (authenticated || typeof value.stream_id !== 'string' || !Number.isSafeInteger(value.sequence) || value.sequence! < 0) { socket.close(); return }
        authenticated = true
        clearTimeout(this.timeout); this.failures = 0; this.stream = value.stream_id ?? ''; this.sequence = value.sequence ?? 0
        this.status('connected'); this.ready()
        this.heartbeat = setInterval(() => {
          if (socket.readyState !== WebSocket.OPEN) return
          socket.send(JSON.stringify({ type: 'ping' }))
          clearTimeout(this.timeout); this.timeout = setTimeout(() => socket.close(), 10000)
        }, 20000)
      } else if (!authenticated) { socket.close(); return }
      else if (value.type === 'pong') clearTimeout(this.timeout)
      else {
        if (value.stream_id !== this.stream || !Number.isSafeInteger(value.sequence)) { socket.close(); return }
        if (value.sequence! <= this.sequence) return
        if (value.sequence! !== this.sequence + 1) this.ready()
        this.sequence = value.sequence!; this.message(value)
      }
    }
    socket.onerror = () => socket.close()
    socket.onclose = event => {
      if (this.socket !== socket || generation !== this.generation) return
      this.socket = null; clearInterval(this.heartbeat); clearTimeout(this.timeout)
      if (event.code === 4401) { this.stop(); this.invalidAuth(); return }
      if (event.code === 4403 || event.code === 4400) { this.status('blocked'); return }
      this.retry()
    }
  }
  private retry() {
    if (!this.token) return
    this.status('reconnecting')
    const delay = Math.min(30000, 1000 * 2 ** Math.min(this.failures++, 5)) + Math.random() * 300
    this.timer = setTimeout(() => { this.timer = undefined; this.open() }, delay)
  }
  stop() {
    this.generation++; this.token = null; clearTimeout(this.timer); this.timer = undefined
    clearTimeout(this.timeout); clearInterval(this.heartbeat)
    const socket = this.socket; this.socket = null
    if (socket) { socket.onclose = null; socket.onmessage = null; socket.onopen = null; socket.onerror = null; socket.close() }
    this.status('disconnected')
  }
}
