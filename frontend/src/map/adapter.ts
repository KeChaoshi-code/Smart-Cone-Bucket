import { mapGlyph } from './glyph'
import type { DeviceType } from '../types'
import { project, unproject, validCoordinate, worldDelta } from './projection'
import { markerContent } from './marker-content'
import { fitViewport, tileScale, zoomAt } from './viewport'
import type { Coordinate } from './projection'
import { geometryPath, geometryRings } from './geometry'
import type { MapGeometry } from './geometry'
export interface Marker { id: number; label: string; position: Coordinate; kind: DeviceType | 'event' | 'task_target' | 'task_actual' | 'cone_parked' | 'alarm'; status: string; eventType?: string; selected?: boolean; zoom?: number }
import { markerKey, markerOffsets } from './marker-key'
export { markerKey } from './marker-key'
export interface MapAdapter {
  addEventMarker(marker: Marker): void
  addDeviceMarker(marker: Marker): void
  updateDeviceMarker(marker: Marker): void
  removeMarker(key: string): void
  updateGeometry(geometry: MapGeometry): void
  removeGeometry(id: string): void
  fitBounds(): void
  focusMarker(marker: Marker): void
  focusArea(points?: Coordinate[]): void
  destroy(): void
}
export class TileMapAdapter implements MapAdapter {
  private markers = new Map<string, { data: Marker; node: HTMLButtonElement; leader: HTMLSpanElement }>()
  private tiles = new Map<string, HTMLImageElement>()
  private tileLayer = document.createElement('div')
  private markerLayer = document.createElement('div')
  private shapeLayer = document.createElementNS('http://www.w3.org/2000/svg', 'svg')
  private shapes = new Map<string, { data: MapGeometry; node: SVGPathElement }>()
  private center: [number, number] = project([116.4, 39.9])
  private markerFrame: number | undefined
  private zoom = 12
  private resize: ResizeObserver
  private listeners = new AbortController()
  private tileError: HTMLElement
  private drag: { x: number; y: number; center: [number, number]; pointerId: number; moved: boolean } | null = null
  private area: Coordinate[] | undefined
  constructor(private host: HTMLElement, private onSelect: (marker: Marker) => void, private tileURL = 'https://tile.openstreetmap.org/{z}/{x}/{y}.png', private onPick?: (point: Coordinate) => void) {
    this.tileLayer.className = 'tile-layer'; this.markerLayer.className = 'marker-layer'
    this.shapeLayer.classList.add('geometry-layer')
    host.append(this.tileLayer, this.shapeLayer, this.markerLayer)
    const controls = document.createElement('div'); controls.className = 'map-controls'
    for (const [text, title, action] of [['+', '放大', () => this.setZoom(this.zoom + 1)], ['−', '缩小', () => this.setZoom(this.zoom - 1)], ['fit', '显示全部标记', () => this.fitBounds()]] as const) {
      const button = document.createElement('button'); button.type = 'button'; if (text === 'fit') button.append(mapGlyph('control')); else button.textContent = text; button.title = title; button.setAttribute('aria-label', title); button.addEventListener('click', action, { signal: this.listeners.signal }); controls.append(button)
    }
    const attribution = document.createElement('a'); attribution.className = 'map-attribution'
    attribution.href = 'https://www.openstreetmap.org/copyright'; attribution.target = '_blank'; attribution.rel = 'noopener'; attribution.textContent = '© OpenStreetMap contributors'
    this.tileError = document.createElement('p'); this.tileError.className = 'tile-error'; this.tileError.textContent = '部分道路底图加载失败，业务标记仍可查看'; this.tileError.hidden = true
    host.append(controls, attribution, this.tileError)
    const options = { signal: this.listeners.signal }
    host.addEventListener('pointerdown', event => {
      if ((event.target as HTMLElement).closest('button,a')) return
      if (event.button !== 0) return
      if (this.drag) return
      this.drag = { x: event.clientX, y: event.clientY, center: [...this.center], pointerId: event.pointerId, moved: false }; host.setPointerCapture(event.pointerId)
    }, options)
    host.addEventListener('pointermove', event => {
      if (!this.drag || this.drag.pointerId !== event.pointerId) return
      this.drag.moved ||= Math.hypot(event.clientX - this.drag.x, event.clientY - this.drag.y) >= 5
      const scale = 2 ** this.zoom
      this.center = [this.drag.center[0] - (event.clientX - this.drag.x) / scale, Math.max(0, Math.min(256, this.drag.center[1] - (event.clientY - this.drag.y) / scale))]
      this.render()
    }, options)
    host.addEventListener('pointerup', event => {
      if (this.drag?.pointerId !== event.pointerId) return
      const start = this.drag; this.drag = null
      if (start && !start.moved && Math.hypot(event.clientX - start.x, event.clientY - start.y) < 5 && this.onPick) {
        const rect = host.getBoundingClientRect(), scale = 2 ** this.zoom
        this.onPick(unproject([this.center[0] + (event.clientX - rect.left - host.clientWidth / 2) / scale,
          this.center[1] + (event.clientY - rect.top - host.clientHeight / 2) / scale]))
      }
    }, options)
    host.addEventListener('pointercancel', () => { this.drag = null }, options)
    host.addEventListener('lostpointercapture', () => { this.drag = null }, options)
    host.addEventListener('wheel', event => {
      event.preventDefault(); const rect = host.getBoundingClientRect()
      this.setZoom(this.zoom + (event.deltaY < 0 ? 1 : -1), [event.clientX - rect.left - host.clientWidth / 2, event.clientY - rect.top - host.clientHeight / 2])
    }, { ...options, passive: false })
    host.addEventListener('dblclick', event => {
      if ((event.target as HTMLElement).closest('button,a')) return
      const rect = host.getBoundingClientRect(); this.setZoom(this.zoom + 1, [event.clientX - rect.left - host.clientWidth / 2, event.clientY - rect.top - host.clientHeight / 2])
    }, options)
    host.addEventListener('keydown', event => {
      if (event.target !== host) return
      if (event.key === '+' || event.key === '=') this.setZoom(this.zoom + 1)
      else if (event.key === '-') this.setZoom(this.zoom - 1)
      else if (event.key === 'Enter' && this.onPick) this.onPick(unproject(this.center))
      else if (['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'].includes(event.key)) {
        const offset = 100 / 2 ** this.zoom
        this.center = [this.center[0] + (event.key === 'ArrowRight' ? offset : event.key === 'ArrowLeft' ? -offset : 0), Math.max(0, Math.min(256, this.center[1] + (event.key === 'ArrowDown' ? offset : event.key === 'ArrowUp' ? -offset : 0)))]
        this.render()
      } else return
      event.preventDefault()
    }, options)
    this.resize = new ResizeObserver(() => this.render()); this.resize.observe(host); this.render()
  }
  private setZoom(value: number, anchor: Coordinate = [0, 0]) {
    const next = zoomAt(this.center, this.zoom, value, anchor)
    this.zoom = next.zoom; this.center = next.center; this.render()
  }
  private key(marker: Marker) { return markerKey(marker) }
  private put(marker: Marker) {
    if (!validCoordinate(marker.position)) { this.removeMarker(this.key(marker)); return }
    const key = this.key(marker)
    let entry = this.markers.get(key)
    if (!entry) {
      const node = document.createElement('button')
      node.addEventListener('click', () => { const current = this.markers.get(key); if (current) this.onSelect(current.data) }, { signal: this.listeners.signal })
      const leader = document.createElement('span'); leader.className = 'marker-leader'; leader.setAttribute('aria-hidden', 'true')
      this.markerLayer.append(leader, node); entry = { data: marker, node, leader }; this.markers.set(key, entry)
    }
    entry.data = marker; entry.node.className = `map-marker ${marker.kind}`
    markerContent(entry.node, marker); this.schedulePositions()
  }
  addEventMarker(marker: Marker) { this.put({ ...marker, kind: 'event' }) }
  addDeviceMarker(marker: Marker) { this.put(marker) }
  updateDeviceMarker(marker: Marker) { this.put(marker) }
  removeMarker(key: string) { const entry = this.markers.get(key); entry?.node.remove(); entry?.leader.remove(); this.markers.delete(key); this.schedulePositions() }
  updateGeometry(data: MapGeometry) {
    let entry = this.shapes.get(data.id)
    if (!entry) {
      const node = document.createElementNS('http://www.w3.org/2000/svg', 'path')
      this.shapeLayer.append(node); entry = { data, node }; this.shapes.set(data.id, entry)
    }
    entry.data = data; entry.node.setAttribute('class', `observed-geometry ${data.kind}`)
    entry.node.setAttribute('fill', data.geometry.type === 'Polygon' && data.kind === 'actual' ? '#16847826' : 'none')
    entry.node.setAttribute('fill-rule', 'evenodd'); entry.node.setAttribute('aria-label', data.label)
    this.positionGeometry(entry)
  }
  removeGeometry(id: string) { this.shapes.get(id)?.node.remove(); this.shapes.delete(id) }
  private positionGeometry(entry: { data: MapGeometry; node: SVGPathElement }) {
    this.shapeLayer.setAttribute('viewBox', `0 0 ${this.host.clientWidth} ${this.host.clientHeight}`)
    entry.node.setAttribute('d', geometryPath(entry.data.geometry, this.center, this.zoom, this.host.clientWidth, this.host.clientHeight))
  }
  focusMarker(marker: Marker) {
    if (!validCoordinate(marker.position)) return
    this.center = project(marker.position); this.zoom = Math.max(2,Math.min(24,marker.zoom??Math.max(this.zoom,20))); this.render()
  }
  focusArea(points?: Coordinate[]) { this.area = points; this.fitBounds() }
  fitBounds() {
    const points = this.area ?? [...this.markers.values()].map(item => item.data.position)
    if (!this.area) for (const shape of this.shapes.values()) points.push(...geometryRings(shape.data.geometry).flat())
    const result = fitViewport(points, this.host.clientWidth, this.host.clientHeight); if (!result) return
    this.center = result.center; this.zoom = result.zoom
    this.render()
  }
  private position(entry: { data: Marker; node: HTMLButtonElement; leader: HTMLSpanElement }, offset: readonly [number,number] = [0,0]) {
    const point = project(entry.data.position); const scale = 2 ** this.zoom
    const x = this.host.clientWidth / 2 + worldDelta(point[0] - this.center[0]) * scale
    const y = this.host.clientHeight / 2 + (point[1] - this.center[1]) * scale
    const left = `${x + offset[0]}px`; const top = `${y + offset[1]}px`
    if (entry.node.style.left !== left) entry.node.style.left = left
    if (entry.node.style.top !== top) entry.node.style.top = top
    entry.node.hidden = x < -160 || y < -160 || x > this.host.clientWidth + 160 || y > this.host.clientHeight + 160
    const length = Math.hypot(...offset)
    entry.leader.hidden = entry.node.hidden || length === 0
    if (length) {
      entry.leader.style.left = `${x}px`; entry.leader.style.top = `${y}px`
      entry.leader.style.width = `${length}px`; entry.leader.style.transform = `rotate(${Math.atan2(offset[1], offset[0])}rad)`
    }
  }
  private schedulePositions() {
    if (this.markerFrame !== undefined) return
    this.markerFrame = requestAnimationFrame(() => { this.markerFrame = undefined; this.positionMarkers() })
  }
  private positionMarkers() {
    if (this.markerFrame !== undefined) { cancelAnimationFrame(this.markerFrame); this.markerFrame = undefined }
    const offsets = markerOffsets([...this.markers.values()].map(entry => entry.data))
    for (const [key, entry] of this.markers) this.position(entry, offsets.get(key))
  }
  private render() {
    const scale = 2 ** this.zoom; const tile = tileScale(this.zoom); const tileCount = tile.count
    const width = this.host.clientWidth; const height = this.host.clientHeight
    const left = this.center[0] * scale - width / 2; const top = this.center[1] * scale - height / 2
    const visible = new Set<string>()
    for (let x = Math.floor(left / tile.size); x <= Math.floor((left + width) / tile.size); x++) {
      for (let y = Math.floor(top / tile.size); y <= Math.floor((top + height) / tile.size); y++) {
        if (y < 0 || y >= tileCount) continue
        const key = `${tile.level}/${x}/${y}`; visible.add(key)
        let image = this.tiles.get(key)
        if (!image) {
          image = document.createElement('img'); image.alt = ''; image.draggable = false; image.width = 256; image.height = 256
          image.addEventListener('error', () => { this.tileError.hidden = false }, { signal: this.listeners.signal })
          image.src = this.tileURL.replace('{z}', String(tile.level)).replace('{x}', String(((x % tileCount) + tileCount) % tileCount)).replace('{y}', String(y))
          this.tileLayer.append(image); this.tiles.set(key, image)
        }
        image.style.width = `${tile.size}px`; image.style.height = `${tile.size}px`
        image.style.left = `${x * tile.size - left}px`; image.style.top = `${y * tile.size - top}px`
      }
    }
    for (const [key, image] of this.tiles) if (!visible.has(key)) { image.remove(); this.tiles.delete(key) }
    this.positionMarkers()
    for (const shape of this.shapes.values()) this.positionGeometry(shape)
  }
  destroy() { if (this.markerFrame !== undefined) cancelAnimationFrame(this.markerFrame); this.listeners.abort(); this.resize.disconnect(); this.host.replaceChildren(); this.markers.clear(); this.tiles.clear(); this.shapes.clear() }
}
