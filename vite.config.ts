/// <reference types="vitest" />
import { defineConfig, loadEnv } from 'vite'
import react from '@vitejs/plugin-react'

// Where `npm run dev` and `npm run preview` send /api/* on your machine.
//
// The app always calls /api/chat on its own origin. In production Netlify
// proxies that to the backend (scripts/netlify-build.sh). Locally nothing did,
// so the dev server answered /api/chat itself with a 404 and the chat showed
// "The service could not be reached" -- the same message as the undeployed
// live site, for a different reason.
//
// The default is the docker compose stack: its nginx on :8080 forwards /api/
// to the backend, whose own port is not published. Run the backend some other
// way and point this at it, e.g. DEV_API_TARGET=http://localhost:8000.
export default defineConfig(({ mode }) => {
  // loadEnv with an empty prefix reads the shell environment and .env files.
  const env = loadEnv(mode, '.', '')
  const apiTarget = env.DEV_API_TARGET || 'http://localhost:8080'
  const proxy = { '/api': { target: apiTarget, changeOrigin: true } }

  return {
    plugins: [react()],
    server: { proxy },
    preview: { proxy },
    test: {
      environment: 'jsdom',
      globals: true,
      setupFiles: './src/test/setup.ts',
      include: ['src/**/*.test.{ts,tsx}'],
    },
  }
})
