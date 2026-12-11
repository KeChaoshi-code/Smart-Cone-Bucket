import test from 'node:test'
import assert from 'node:assert/strict'
import { allPages } from '../src/services/api.ts'
test('overlapping live list pages do not inflate event/device counts or overwrite newer records',async()=>{
  const original=globalThis.fetch
  const rows=Array.from({length:200},(_,i)=>({id:i+1,updated_at:'2026-10-14T00:00:02Z'}))
  globalThis.fetch=async url=>new Response(JSON.stringify(url.includes('offset=0')?rows:[{id:200,updated_at:'2026-10-14T00:00:01Z'},{id:201,updated_at:'2026-10-14T00:00:03Z'}]))
  try {
    const result=await allPages('/api/v1/events',new AbortController().signal)
    assert.equal(result.length,201)
    assert.equal(result.find(r=>r.id===200).updated_at,'2026-10-14T00:00:02Z')
    assert.equal(result.at(-1).id,201)
  } finally {globalThis.fetch=original}
})
