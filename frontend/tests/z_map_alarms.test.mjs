import test from 'node:test'
import assert from 'node:assert/strict'
import { alarmMarkers, alarmLocation } from '../src/services/map-alarms.ts'
import { markerKey, markerOffsets } from '../src/map/marker-key.ts'
const event = { id:8,location:{type:'Point',coordinates:[106.54,29.56]} }
const alarm = { id:7,device_id:7,event_id:8,title:'主控链路丢失',status:'open' }
test('alarm map uses last reported device position with source and timestamp, without inventing incident position', () => {
  const statuses = new Map([[7,{current_position:{type:'Point',coordinates:[106.55,29.57]},position_recorded_at:'2026-10-13T12:00:00Z'}]])
  const location = alarmLocation(alarm,statuses,[event])
  assert.deepEqual(location.position,[106.55,29.57])
  assert.equal(location.source,'设备最后上报位置')
  assert.equal(location.recordedAt,'2026-10-13T12:00:00Z')
  assert.equal(alarmMarkers([alarm],statuses,[event])[0].kind,'alarm')
})
test('alarm map falls back to explicitly labelled associated event and omits unknown or invalid positions', () => {
  assert.equal(alarmLocation(alarm,new Map(),[event]).source,'关联道路事件位置')
  assert.equal(alarmLocation(alarm,new Map(),[event]).recordedAt,null)
  assert.equal(alarmLocation(alarm,new Map(),[]),undefined)
  const invalid = new Map([[7,{current_position:{coordinates:[NaN,29]}}]])
  assert.equal(alarmMarkers([alarm],invalid,[]).length,0)
  assert.deepEqual(alarmLocation(alarm,invalid,[event]).position,event.location.coordinates)
})
test('resolved and closed alarms leave the live risk map while acknowledged alarms remain', () => {
  const alarms=['open','acknowledged','resolved','closed'].map((status,id)=>({...alarm,id,status}))
  assert.deepEqual(alarmMarkers(alarms,new Map(),[event]).map(m=>m.id),[0,1])
})
test('alarm and device IDs never collide and co-located points retain actual coordinates', () => {
  const markers=['alarm','triangle','event','task_actual','cone_parked'].map(kind=>({id:7,kind,position:[106.54,29.56]}))
  assert.equal(new Set(markers.map(markerKey)).size,5)
  const original=JSON.stringify(markers)
  const offsets=markerOffsets(markers)
  assert.equal(offsets.size,5)
  assert.equal(new Set([...offsets.values()].map(JSON.stringify)).size,5)
  assert.equal(JSON.stringify(markers),original)
})
