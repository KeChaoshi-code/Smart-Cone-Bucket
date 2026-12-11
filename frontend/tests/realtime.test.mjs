import test from 'node:test'
import assert from 'node:assert/strict'
import { RealtimeConnection } from '../src/services/realtime-connection.ts'
class Socket {
  static OPEN = 1
  static instances = []
  readyState = 1
  constructor(url) { this.url = url; this.sent = []; Socket.instances.push(this) }
  send(value) { this.sent.push(JSON.parse(value)) }
  close() { this.closed = true }
  frame(value) { this.onmessage?.({data:JSON.stringify(value)}) }
}
globalThis.WebSocket = Socket
function service() {
  const received = []; const statuses = []; let ready = 0; let invalid = 0
  const client = new RealtimeConnection(()=> 'ws://fixture/ws/realtime',value=>received.push(value),()=>ready++,value=>statuses.push(value),()=>invalid++)
  return {client,received,statuses,ready:()=>ready,invalid:()=>invalid}
}
const frame = (type,sequence) => ({type,timestamp:'2026-10-13T00:00:00Z',data:{},sequence,stream_id:'fixture'})
test('one connection, token outside URL, stop clears handlers and socket',()=>{
  const s=service();s.client.connect('fixture-secret');const socket=Socket.instances.at(-1)
  s.client.connect('fixture-secret');assert.equal(Socket.instances.at(-1),socket)
  socket.onopen();assert.deepEqual(socket.sent[0],{type:'authenticate',token:'fixture-secret'})
  assert.equal(socket.url.includes('fixture-secret'),false)
  socket.frame(frame('ready',0));assert.equal(s.ready(),1)
  s.client.stop();assert.equal(socket.closed,true);assert.equal(socket.onmessage,null)
})
test('sequence duplicates ignored; gaps resync; changed session closes old socket',()=>{
  const s=service();s.client.connect('fixture');const socket=Socket.instances.at(-1)
  socket.frame(frame('ready',0));socket.frame(frame('device_position_updated',1));socket.frame(frame('device_position_updated',1));socket.frame(frame('event_created',3))
  assert.equal(s.received.length,2);assert.equal(s.ready(),2)
  s.client.connect('new-fixture');assert.equal(socket.closed,true);assert.notEqual(Socket.instances.at(-1),socket)
  s.client.stop()
})
test('auth rejection clears login; transient disconnect retry cancelled on logout',()=>{
  const s=service();s.client.connect('fixture');Socket.instances.at(-1).onclose({code:4401})
  assert.equal(s.invalid(),1)
  s.client.connect('fixture');Socket.instances.at(-1).onclose({code:1006})
  assert.equal(s.statuses.at(-1),'reconnecting')
  const count=Socket.instances.length;s.client.stop();assert.equal(Socket.instances.length,count)
})
test('database unavailable close retries without discarding Web login',()=>{
  const s=service();s.client.connect('fixture');Socket.instances.at(-1).onclose({code:1013})
  assert.equal(s.invalid(),0);assert.equal(s.statuses.at(-1),'reconnecting');s.client.stop()
})
test('duplicate ready and pre-auth business frames close invalid connections',()=>{
  const s=service();s.client.connect('fixture');let socket=Socket.instances.at(-1)
  socket.frame(frame('event_created',1));assert.equal(socket.closed,true);assert.equal(s.received.length,0)
  s.client.stop();s.client.connect('fixture');socket=Socket.instances.at(-1)
  socket.frame(frame('ready',0));socket.frame(frame('ready',0))
  assert.equal(socket.closed,true);assert.equal(s.ready(),1);s.client.stop()
})
test('WebSocket constructor errors schedule a cancellable retry',()=>{
  const previous=globalThis.WebSocket
  globalThis.WebSocket=class {constructor(){throw new Error('fixture unavailable')}}
  const s=service()
  try {assert.doesNotThrow(()=>s.client.connect('fixture'));assert.equal(s.statuses.at(-1),'reconnecting')}
  finally {s.client.stop();globalThis.WebSocket=previous}
})
test('unexpected stream closes the connection instead of repeatedly requesting snapshots',()=>{
  const s=service();s.client.connect('fixture');const socket=Socket.instances.at(-1)
  socket.frame(frame('ready',0));socket.frame({...frame('event_updated',1),stream_id:'different'})
  assert.equal(socket.closed,true);assert.equal(s.received.length,0);assert.equal(s.ready(),1);s.client.stop()
})
