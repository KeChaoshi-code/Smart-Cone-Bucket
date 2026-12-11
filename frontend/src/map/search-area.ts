import type { Coordinate } from './projection'
import { validCoordinate } from './projection'
import type { RoadEvent } from '../types'

export interface SearchArea {
  id: string; name: string; address: string; position: Coordinate
  kind: 'city' | 'place'; boundaries?: Coordinate[][]; radiusM?: number
}
export function distanceMeters(a: Coordinate, b: Coordinate): number {
  const rad = Math.PI / 180, lat = (b[1] - a[1]) * rad, lng = (b[0] - a[0]) * rad
  const h = Math.sin(lat / 2) ** 2 + Math.cos(a[1] * rad) * Math.cos(b[1] * rad) * Math.sin(lng / 2) ** 2
  return 6371008.8 * 2 * Math.asin(Math.sqrt(Math.min(1, Math.max(0, h))))
}
function inRing(point: Coordinate, ring: readonly Coordinate[]): boolean {
  let inside = false
  for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
    const a = ring[j]!, b = ring[i]!
    const cross = (point[0] - a[0]) * (b[1] - a[1]) - (point[1] - a[1]) * (b[0] - a[0])
    if (Math.abs(cross) < 1e-10 && point[0] >= Math.min(a[0], b[0]) - 1e-10 && point[0] <= Math.max(a[0], b[0]) + 1e-10 && point[1] >= Math.min(a[1], b[1]) - 1e-10 && point[1] <= Math.max(a[1], b[1]) + 1e-10) return true
    if ((a[1] > point[1]) !== (b[1] > point[1]) && point[0] < (b[0] - a[0]) * (point[1] - a[1]) / (b[1] - a[1]) + a[0]) inside = !inside
  }
  return inside
}
export function withinArea(point: Coordinate, area?: SearchArea): boolean {
  if (!validCoordinate(point)) return false
  if (!area) return true
  if (area.kind === 'city') return !!area.boundaries?.some(ring => ring.length >= 3 && inRing(point, ring))
  return distanceMeters(point, area.position) <= (area.radiusM ?? 2000)
}
// Boundaries are WGS84 and may contain several disjoint city/island polygons.
export function areaPoints(area: SearchArea): Coordinate[] {
  if (area.kind === 'city') return area.boundaries?.flat() ?? [area.position]
  const dy = (area.radiusM ?? 2000) / 111195, dx = dy / Math.max(.01, Math.cos(area.position[1] * Math.PI / 180))
  const points: Coordinate[] = [[area.position[0] - dx, area.position[1] - dy], [area.position[0] + dx, area.position[1] + dy]]
  return points.filter(validCoordinate)
}
export function matchesEvent(event: RoadEvent, keyword: string): boolean {
  const words = keyword.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean)
  const text = `${event.event_code} ${event.title} ${event.road_name ?? ''} ${event.description ?? ''} ${event.event_type}`.toLocaleLowerCase()
  return words.every(word => text.includes(word))
}
