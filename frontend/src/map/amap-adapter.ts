import type { AMapInstance, AMapMarker, AMapOverlay, AMapSDK } from './amap-sdk'
import type { MapAdapter, Marker } from './adapter'
import { markerKey, markerOffsets } from './marker-key'
import { markerContent } from './marker-content'
import { geometryRings } from './geometry'
import type { MapGeometry } from './geometry'
import { gcjToWgs, wgsToGcj } from './coordinates'
import { unproject, validCoordinate } from './projection'
import { fitViewport } from './viewport'
import type { Coordinate } from './projection'
import { mapGlyph } from './glyph'

export class AMapAdapter implements MapAdapter {
  private map: AMapInstance
  private markers = new Map<string, { data: Marker; overlay: AMapMarker; button: HTMLButtonElement; leader: HTMLElement }>()
  private shapes = new Map<string, AMapOverlay>()
  private listeners = new AbortController()
  private markerFrame: number | undefined
  private area: Coordinate[] | undefined
  readonly ready: Promise<boolean>
  private finishReady: ((success: boolean) => void) | undefined
  constructor(private host: HTMLElement, private sdk: AMapSDK, private onSelect: (marker: Marker) => void, onPick?: (position: Coordinate) => void) {
    this.map = new sdk.Map(host, { viewMode: '2D', zoom: 12, zooms: [3, 20], center: wgsToGcj([116.4, 39.9]), resizeEnable: true, mapStyle: 'amap://styles/normal', keyboardEnable: false, cursor: onPick ? 'crosshair' : 'grab' })
    this.ready = new Promise(resolve => {
      const timer = setTimeout(() => resolve(false), 12000)
      this.finishReady = success => { clearTimeout(timer); resolve(success) }
      this.map.on('complete', () => this.finishReady?.(true))
    })
    this.map.addControl(new sdk.Scale({ position: 'LB' }))
    if (onPick) this.map.on('click', event => onPick(gcjToWgs([event.lnglat.getLng(), event.lnglat.getLat()])))
    const controls = document.createElement('div'); controls.className = 'map-controls'
    for (const [label, title, action] of [['+', '放大到道路局部', () => this.map.setZoom(Math.min(20, this.map.getZoom() + 1))], ['−', '缩小', () => this.map.setZoom(Math.max(3, this.map.getZoom() - 1))], ['fit', '显示全部标记', () => this.fitBounds()]] as const) {
      const button = document.createElement('button'); button.type = 'button'; button.title = title; button.setAttribute('aria-label', title)
      if (label === 'fit') button.append(mapGlyph('control')); else button.textContent = label
      button.addEventListener('click', event => { event.stopPropagation(); action() }, { signal: this.listeners.signal }); controls.append(button)
    }
    host.append(controls)
    host.addEventListener('keydown', event => {
      if (event.target !== host) return
      if (event.key === '+' || event.key === '=') this.map.setZoom(Math.min(20, this.map.getZoom() + 1))
      else if (event.key === '-') this.map.setZoom(Math.max(3, this.map.getZoom() - 1))
      else if (event.key === 'Enter' && onPick) { const center = this.map.getCenter(); onPick(gcjToWgs([center.getLng(), center.getLat()])) }
      else if (['ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(event.key)) this.map.panBy(event.key === 'ArrowLeft' ? 100 : event.key === 'ArrowRight' ? -100 : 0, event.key === 'ArrowUp' ? 100 : event.key === 'ArrowDown' ? -100 : 0)
      else return
      event.preventDefault()
    }, { signal: this.listeners.signal })
  }
  private put(marker: Marker) {
    const key = markerKey(marker)
    if (!validCoordinate(marker.position)) { this.removeMarker(key); return }
    let entry = this.markers.get(key)
    if (!entry) {
      const root = document.createElement('div'); root.className = 'amap-pin-root'
      const button = document.createElement('button'), leader = document.createElement('span')
      leader.className = 'marker-leader'; leader.setAttribute('aria-hidden', 'true'); root.append(leader, button)
      button.addEventListener('click', event => { event.stopPropagation(); const current = this.markers.get(key); if (current) this.onSelect(current.data) }, { signal: this.listeners.signal })
      const overlay = new this.sdk.Marker({ position: wgsToGcj(marker.position), content: root, anchor: 'center', offset: new this.sdk.Pixel(0, 0), zIndex: marker.kind === 'alarm' ? 150 : 110 })
      overlay.setMap(this.map); entry = { data: marker, overlay, button, leader }; this.markers.set(key, entry)
    }
    entry.data = marker; entry.overlay.setPosition(wgsToGcj(marker.position))
    entry.button.className = `map-marker amap-business-marker ${marker.kind}`; markerContent(entry.button, marker)
    this.scheduleOffsets()
  }
  private scheduleOffsets() {
    if (this.markerFrame !== undefined) return
    this.markerFrame = requestAnimationFrame(() => { this.markerFrame = undefined; this.offsetMarkers() })
  }
  private offsetMarkers() {
    const offsets = markerOffsets([...this.markers.values()].map(entry => entry.data))
    for (const [key, entry] of this.markers) {
      const [x, y] = offsets.get(key) ?? [0, 0]
      entry.button.style.left = `${x}px`; entry.button.style.top = `${y}px`
      const length = Math.hypot(x, y); entry.leader.hidden = length === 0
      entry.leader.style.width = `${length}px`; entry.leader.style.transform = `rotate(${Math.atan2(y, x)}rad)`
    }
  }
  addEventMarker(marker: Marker) { this.put({ ...marker, kind: 'event' }) }
  addDeviceMarker(marker: Marker) { this.put(marker) }
  updateDeviceMarker(marker: Marker) { this.put(marker) }
  removeMarker(key: string) { const entry = this.markers.get(key); if (entry) this.map.remove(entry.overlay); this.markers.delete(key); this.scheduleOffsets() }
  updateGeometry(data: MapGeometry) {
    this.removeGeometry(data.id)
    const rings = geometryRings(data.geometry)
    if (!rings.length) return
    const paths = rings.map(ring => ring.map(wgsToGcj))
    const options = { path: data.geometry.type === 'Polygon' ? paths : paths[0], strokeColor: data.kind === 'actual' ? '#168478' : data.kind === 'history' ? '#9a45b4' : '#436ab3', strokeWeight: 4, strokeStyle: data.kind === 'actual' ? 'solid' : 'dashed', strokeDasharray: data.kind === 'history' ? [3, 6] : [9, 6], fillColor: '#168478', fillOpacity: .12, bubble: true }
    const overlay = data.geometry.type === 'Polygon' ? new this.sdk.Polygon(options) : new this.sdk.Polyline(options)
    overlay.setMap(this.map); this.shapes.set(data.id, overlay)
  }
  removeGeometry(id: string) { const shape = this.shapes.get(id); if (shape) this.map.remove(shape); this.shapes.delete(id) }
  focusMarker(marker: Marker) { if (validCoordinate(marker.position)) this.map.setZoomAndCenter(Math.max(3,Math.min(20,marker.zoom??20)), wgsToGcj(marker.position)) }
  focusArea(points?: Coordinate[]) { this.area = points; this.fitBounds() }
  fitBounds() {
    if (this.area) {
      const view = fitViewport(this.area.filter(validCoordinate).map(wgsToGcj), this.host.clientWidth, this.host.clientHeight)
      if (view) this.map.setZoomAndCenter(view.zoom, unproject(view.center))
      return
    }
    const overlays: AMapOverlay[] = [...[...this.markers.values()].map(entry => entry.overlay), ...this.shapes.values()]
    if (overlays.length) this.map.setFitView(overlays, false, [90, 80, 80, 80], 17)
  }
  destroy() { if (this.markerFrame !== undefined) cancelAnimationFrame(this.markerFrame); this.finishReady?.(false); this.listeners.abort(); this.map.destroy(); this.markers.clear(); this.shapes.clear(); this.host.replaceChildren() }
}
