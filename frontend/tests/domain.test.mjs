import test from 'node:test'
import assert from 'node:assert/strict'
import { project, unproject, validCoordinate, bounds } from '../src/map/projection.ts'
import { metrics } from '../src/services/labels.ts'

test('WGS84 projection roundtrip preserves longitude/latitude order', () => {
  for (const point of [[116.4,39.9],[-73.985,40.75],[0,0],[179,70]]) {
    const result = unproject(project(point))
    assert.ok(Math.abs(result[0] - point[0]) < 1e-8)
    assert.ok(Math.abs(result[1] - point[1]) < 1e-8)
  }
  assert.equal(validCoordinate([181,0]), false)
  assert.equal(validCoordinate([0,91]), false)
  assert.equal(validCoordinate([NaN,0]), false)
  assert.throws(() => project([181,0]))
})
test('fit bounds handles empty sets, single points and date-line crossing', () => {
  assert.equal(bounds([]), null)
  assert.deepEqual(bounds([[116.4,39.9]]).span, [0,0])
  const result = bounds([[179,10],[-179,11]])
  assert.ok(result.span[0] < 2)
  assert.ok(Math.abs(Math.abs(unproject(result.center)[0]) - 180) < 1e-8)
})
test('dashboard uses reported status and does not count missing data as online', () => {
  const devices = [{id:1},{id:2},{id:3}]
  const statuses = new Map([[1,{online_status:'online',work_status:'deployed',health_status:'normal',warning_state:'none'}],[2,{online_status:'offline',work_status:'standby',health_status:'fault',warning_state:'unknown'}]])
  const events = [{event_status:'active'},{event_status:'pending'},{event_status:'closed'},{event_status:'invalid'}]
  assert.deepEqual(metrics(devices,statuses,events).map(item => item.value), [3,1,1,1,1,1])
})
test('manual cone control, following, parking and rejoining count as field work', () => {
  const devices=[{id:1},{id:2},{id:3},{id:4}]
  const statuses=new Map(['manual_control','following','parked','rejoining'].map((work_status,index)=>[index+1,{online_status:'online',work_status,health_status:'normal',warning_state:'none'}]))
  assert.equal(metrics(devices,statuses,[])[2].value,4)
})
