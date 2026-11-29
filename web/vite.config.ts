import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 开发模式代理到本地 FastAPI；生产构建产物由 FastAPI 同源托管。
export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: { '/api': 'http://127.0.0.1:8000' },
  },
})