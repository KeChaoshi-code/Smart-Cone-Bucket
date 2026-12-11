import test from 'node:test'
import assert from 'node:assert/strict'
import { backendProxies } from '../backend-proxy.ts'

test('default Web routes retain the original management backend', () => {
  const routes = backendProxies()
  assert.deepEqual(Object.keys(routes), ['/video', '/ws', '/health', '/api'])
  assert.ok(Object.values(routes).every(route => route.target === 'http://127.0.0.1:8000'))
  assert.equal(routes['/ws'].ws, true)
})

test('all HTTP and WebSocket routes can use an independent backend', () => {
  const routes = backendProxies('http://127.0.0.1:19123/')
  assert.ok(Object.values(routes).every(route => route.target === 'http://127.0.0.1:19123'))
  assert.equal(routes['/ws'].ws, true)
})

test('proxy configuration refuses credential URLs without echoing their values', () => {
  for (const target of ['http://user:private-value@localhost:8000', 'file:///tmp/backend',
    'http://localhost:8000/api', 'http://localhost:8000?token=private-value', 'http://localhost:8000/#fragment',
    'http://localhost:8000/\n']) {
    assert.throws(() => backendProxies(target), error => !error.message.includes('private-value'))
  }
})
