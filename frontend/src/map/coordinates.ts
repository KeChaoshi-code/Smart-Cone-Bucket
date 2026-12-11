// WGS84/GCJ-02 formula adapted from wandergis/coordtransform (MIT).
// Copyright (c) 2015 记忆的残骸. See public/THIRD_PARTY_NOTICES.txt.
// Conversion is for internet-map display/picking, not survey-grade positioning.
import { validCoordinate } from './projection'
import type { Coordinate } from './projection'
const AXIS = 6378245
const ECCENTRICITY = 0.00669342162296594323
function inChina([lng, lat]: Coordinate) { return lng > 73.66 && lng < 135.05 && lat > 3.86 && lat < 53.55 }
function offset(x: number, y: number): [number, number] {
  const common = (20 * Math.sin(6 * x * Math.PI) + 20 * Math.sin(2 * x * Math.PI)) * 2 / 3
  let latitude = -100 + 2 * x + 3 * y + .2 * y * y + .1 * x * y + .2 * Math.sqrt(Math.abs(x)) + common
  latitude += (20 * Math.sin(y * Math.PI) + 40 * Math.sin(y / 3 * Math.PI)) * 2 / 3
  latitude += (160 * Math.sin(y / 12 * Math.PI) + 320 * Math.sin(y * Math.PI / 30)) * 2 / 3
  let longitude = 300 + x + 2 * y + .1 * x * x + .1 * x * y + .1 * Math.sqrt(Math.abs(x)) + common
  longitude += (20 * Math.sin(x * Math.PI) + 40 * Math.sin(x / 3 * Math.PI)) * 2 / 3
  longitude += (150 * Math.sin(x / 12 * Math.PI) + 300 * Math.sin(x / 30 * Math.PI)) * 2 / 3
  return [longitude, latitude]
}
export function wgsToGcj(point: Coordinate): [number, number] {
  if (!validCoordinate(point)) throw new Error('空间坐标无效')
  if (!inChina(point)) return [...point]
  const [lng, lat] = point
  const [dx, dy] = offset(lng - 105, lat - 35)
  const radians = lat / 180 * Math.PI
  const magic = 1 - ECCENTRICITY * Math.sin(radians) ** 2
  const root = Math.sqrt(magic)
  return [lng + dx * 180 / (AXIS / root * Math.cos(radians) * Math.PI), lat + dy * 180 / (AXIS * (1 - ECCENTRICITY) / (magic * root) * Math.PI)]
}
export function gcjToWgs(point: Coordinate): [number, number] {
  if (!validCoordinate(point)) throw new Error('空间坐标无效')
  if (!inChina(point)) return [...point]
  let estimate: [number, number] = [...point]
  // Solve the forward transform rather than applying its offset only once.
  for (let i = 0; i < 12; i++) {
    const converted = wgsToGcj(estimate)
    const dx = converted[0] - point[0], dy = converted[1] - point[1]
    estimate = [estimate[0] - dx, estimate[1] - dy]
    if (Math.max(Math.abs(dx), Math.abs(dy)) < 1e-9) break
  }
  return estimate
}
