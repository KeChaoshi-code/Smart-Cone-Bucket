import type { ObservedGeometry } from '../types'
import { project, validCoordinate, worldDelta } from './projection'
import type { Coordinate } from './projection'

export interface MapGeometry { id: string; label: string; kind: 'actual' | 'track' | 'history'; geometry: ObservedGeometry }
export function geometryRings(geometry: ObservedGeometry): readonly (readonly Coordinate[])[] {
  const rings = geometry.type === 'LineString' ? [geometry.coordinates] : geometry.coordinates
  if (!rings.length || rings.some(ring => ring.length < (geometry.type === 'Polygon' ? 4 : 2) || ring.some(point => !validCoordinate(point)))) return []
  if (geometry.type === 'Polygon' && rings.some(ring => ring[0]![0] !== ring.at(-1)![0] || ring[0]![1] !== ring.at(-1)![1])) return []
  return rings
}
export function geometryPath(geometry: ObservedGeometry, center: readonly [number, number], zoom: number, width: number, height: number): string {
  return geometryRings(geometry).map(ring => ring.map((point,index) => {
    const projected = project(point)
    const x = width / 2 + worldDelta(projected[0] - center[0]) * 2 ** zoom
    const y = height / 2 + (projected[1] - center[1]) * 2 ** zoom
    return `${index ? 'L' : 'M'}${x},${y}`
  }).join(' ') + (geometry.type === 'Polygon' ? ' Z' : '')).join(' ')
}
