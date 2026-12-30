import { svelte } from '@sveltejs/vite-plugin-svelte'
import { defineConfig, loadEnv } from 'vite'

const port = loadEnv('', '.', 'CHENGTAI_').CHENGTAI_PORT ?? '8000'

export default defineConfig({
  plugins: [svelte()],
  server: {
    host: '127.0.0.1',
    port: 5173,
    strictPort: true,
    proxy: {
      '/api': { target: 'http://127.0.0.1:' + port, changeOrigin: false },
    },
  },
})
