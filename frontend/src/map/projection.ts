export type Coordinate = readonly [number, number]
export function validCoordinate(point: Coordinate): boolean {
  return point.length === 2 && Number.isFinite(point[0]) && Number.isFinite(point[1]) && Math.abs(point[0]) <= 180 && Math.abs(point[1]) <= 90
}
// Input/output business coordinates stay WGS84 (EPSG:4326).
// Only the tile rendering projection is Web Mercator; no GCJ-02 offset.
export function project(point: Coordinate): [number, number] {
  if (!validCoordinate(point)) throw new Error('空间坐标无效')
  const latitude = Math.max(-85.05112878, Math.min(85.05112878, point[1]))
  const sine = Math.sin(latitude * Math.PI / 180)
  return [(point[0] + 180) / 360 * 256, (0.5 - Math.log((1 + sine) / (1 - sine)) / (4 * Math.PI)) * 256]
}
export function unproject(point: Coordinate): [number, number] {
  return [((point[0] / 256 * 360) % 360 + 360) % 360 - 180, Math.atan(Math.sinh(Math.PI * (1 - 2 * point[1] / 256))) * 180 / Math.PI]
}
export function worldDelta(value: number): number { return ((value + 128) % 256 + 256) % 256 - 128 }
export function bounds(points: Coordinate[]): { center: [number, number]; span: [number, number] } | null {
  const valid = points.filter(validCoordinate).map(project)
  if (!valid.length) return null
  const xs = valid.map(p => p[0]).sort((a, b) => a - b)
  let gap = -1; let start = xs[0]!
  for (let i = 0; i < xs.length; i++) {
    const current = xs[i]!; const next = xs[(i + 1) % xs.length]! + (i === xs.length - 1 ? 256 : 0)
    if (next - current > gap) { gap = next - current; start = next % 256 }
  }
  const width = 256 - gap
  let minY = Infinity; let maxY = -Infinity
  for (const point of valid) { minY = Math.min(minY, point[1]); maxY = Math.max(maxY, point[1]) }
  return { center: [(start + width / 2) % 256, (minY + maxY) / 2], span: [width, maxY - minY] }
}
