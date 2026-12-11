import { bounds } from './projection'
import type { Coordinate } from './projection'
export const TILE_MAX_ZOOM = 24
export const TILE_NATIVE_ZOOM = 19
export function zoomAt(center: Coordinate, oldZoom: number, requestedZoom: number, anchor: Coordinate): { center: [number, number]; zoom: number } {
  const zoom = Math.max(2, Math.min(TILE_MAX_ZOOM, requestedZoom))
  return { zoom, center: [center[0] + anchor[0] / 2 ** oldZoom - anchor[0] / 2 ** zoom,
    Math.max(0, Math.min(256, center[1] + anchor[1] / 2 ** oldZoom - anchor[1] / 2 ** zoom))] }
}
export function tileScale(zoom: number) {
  const level = Math.min(TILE_NATIVE_ZOOM, zoom)
  return { level, count: 2 ** level, size: 256 * 2 ** (zoom - level) }
}
export function fitViewport(points: Coordinate[], width: number, height: number, maxZoom = 17) {
  const area = bounds(points)
  if (!area) return undefined
  return { center: area.center, zoom: Math.max(3, Math.min(maxZoom, Math.floor(Math.log2(Math.min(Math.max(64,width-160) / Math.max(area.span[0],.0001), Math.max(64,height-160) / Math.max(area.span[1],.0001)))))) }
}
