import { fileURLToPath, URL } from 'node:url'

import tailwindcss from '@tailwindcss/vite'
import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// Порт бэкенда берётся из окружения, а дефолт — тот, что описан в контуре.
// Захардкоженный порт означал бы, что занятый 8000 на машине разработчика
// чинится правкой конфига в git.
const apiTarget = process.env.VITE_API_PROXY_TARGET ?? 'http://localhost:8000'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      '@': fileURLToPath(new URL('./src', import.meta.url)),
    },
  },
  server: {
    // Явный IPv4-loopback: по умолчанию Vite слушает только [::1], и на хостах,
    // где IPv6-loopback недоступен, dev-сервер «поднялся», но не отвечает.
    host: '127.0.0.1',
    port: 8080,
    strictPort: true,
    proxy: {
      '/api': {
        target: apiTarget,
        // changeOrigin НЕ включён — и это не забывчивость.
        //
        // Он переписывает заголовок `Host` на хост цели (`127.0.0.1:8010`),
        // тогда как браузер шлёт `Origin: http://localhost:8080`. Бэкенд
        // проверяет небезопасные методы сравнением этих двух значений (CSRF,
        // `api/auth.py::_same_site`) и на таком расхождении отвечает 403 — то
        // есть вход в dev-контуре не работает, а в поставке работает.
        //
        // В поставке nginx передаёт `Host $host`, то есть хост, который видит
        // браузер. Выключенный changeOrigin делает dev-контур таким же — это
        // ближе к поставке, чем ослабление проверки на бэкенде ради разработки.
        changeOrigin: false,
      },
    },
  },
})
