import test from 'node:test'
import assert from 'node:assert/strict'
import { accountValidation, PASSWORD_MIN_LENGTH } from '../src/services/users.ts'
test('new accounts accept five characters and reject shorter passwords or mismatched confirmation',()=>{
  assert.equal(PASSWORD_MIN_LENGTH,5)
  assert.equal(accountValidation('admin','abcde','abcde'),'')
  assert.match(accountValidation('admin','abcd','abcd'),/至少 5/)
  assert.match(accountValidation('admin','abcde','wrong'),/不一致/)
  assert.equal(accountValidation('管理员','五个中文密码','五个中文密码'),'')
  assert.match(accountValidation('bad name','abcde','abcde'),/用户名/)
})
