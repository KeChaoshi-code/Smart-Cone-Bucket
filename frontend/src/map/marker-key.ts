import type { Marker } from './adapter'
export function markerKey(marker: Marker): string {
  return `${marker.kind === 'event' || marker.kind === 'alarm' ? marker.kind : marker.kind.startsWith('task_') || marker.kind === 'cone_parked' ? marker.kind : 'device'}-${marker.id}`
}

// Display co-located objects separately without changing their WGS84 positions.
export function markerOffsets(markers: readonly Marker[]): Map<string, readonly [number, number]> {
  const groups = new Map<string, Marker[]>()
  for (const marker of markers) {
    const key = `${marker.position[0]},${marker.position[1]}`
    const group = groups.get(key) ?? []; group.push(marker); groups.set(key, group)
  }
  const offsets = new Map<string, readonly [number, number]>()
  for (const group of groups.values()) {
    group.sort((a,b) => markerKey(a).localeCompare(markerKey(b)))
    group.forEach((marker,index) => {
      if (group.length === 1) offsets.set(markerKey(marker), [0,0])
      else {
        const angle = -Math.PI / 2 + index * 2 * Math.PI / group.length
        offsets.set(markerKey(marker), [Math.cos(angle) * 60, Math.sin(angle) * 60])
      }
    })
  }
  return offsets
}
