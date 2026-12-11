import { defineConfig, loadEnv } from 'vite'
import vue from '@vitejs/plugin-vue'
import { amapProxies } from './amap-proxy.ts'
import { fileURLToPath } from 'node:url'

const healthProxy = {
  '/video': { target: 'http://127.0.0.1:8000', changeOrigin: true },
  '/ws': { target: 'http://127.0.0.1:8000', changeOrigin: true, ws: true },
  '/health': { target: 'http://127.0.0.1:8000', changeOrigin: true },
  '/api': { target: 'http://127.0.0.1:8000', changeOrigin: true },
}

export default defineConfig(({ mode, command, isPreview }) => {
  const env = loadEnv(mode, fileURLToPath(new URL('.', import.meta.url)), '')
  const code = (process.env.AMAP_SECURITY_JSCODE ?? env.AMAP_SECURITY_JSCODE ?? '').trim()
  const key = (process.env.VITE_AMAP_KEY ?? env.VITE_AMAP_KEY ?? '').trim()
  if ((command === 'serve' || isPreview) && key && !code) throw new Error('请在 frontend/.env.local 私下填写 AMAP_SECURITY_JSCODE；不要使用 VITE_ 前缀保存安全密钥。')
  if (code && !/^[A-Za-z0-9_-]{8,128}$/.test(code)) throw new Error('高德安全密钥格式无效，请检查本机配置；未输出密钥。')
  const proxy = { ...healthProxy, ...amapProxies(code) }
  return { plugins: [vue()], server: { host: '0.0.0.0', port: 8080, strictPort: true, proxy }, preview: { port: 4173, strictPort: true, proxy } }
})
