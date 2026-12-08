import { readFileSync } from 'fs';
import path from 'path';
import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';
import tailwindcss from '@tailwindcss/vite';
import { VitePWA } from 'vite-plugin-pwa';
import { apiProxy, createApiProxyState } from './vite-api-proxy.ts';

// alp gui sets the proxy target without exposing an absolute API URL to the
// browser, so requests stay on Vite's origin even on a custom frontend port.
// The default is 127.0.0.1, where `alp serve` listens: `localhost` can
// resolve to ::1 first, and nothing listens there.
const apiTarget = process.env.ALP_VITE_PROXY_TARGET
  || process.env.VITE_API_URL
  || 'http://127.0.0.1:8000';
const apiState = createApiProxyState(apiTarget);

// `make versions` keeps package.json at the release version, so the UI shows
// the same number as the desktop bundle and the Python package.
const { version: appVersion } = JSON.parse(
  readFileSync(path.resolve(import.meta.dirname, 'package.json'), 'utf8'),
) as { version: string };

export default defineConfig({
  define: {
    __APP_VERSION__: JSON.stringify(appVersion),
  },
  resolve: {
    alias: {
      '@': path.resolve(import.meta.dirname, './src'),
    },
  },
  plugins: [
    react(),
    tailwindcss(),
    VitePWA({
      registerType: 'autoUpdate',
      manifest: {
        name: 'ALP',
        short_name: 'ALP',
        description: 'Local-first AI agents on your own hardware',
        theme_color: '#161618',
        background_color: '#161618',
        display: 'standalone',
        icons: [
          { src: 'pwa-192x192.png', sizes: '192x192', type: 'image/png' },
          { src: 'pwa-512x512.png', sizes: '512x512', type: 'image/png' },
          {
            src: 'pwa-maskable-512x512.png',
            sizes: '512x512',
            type: 'image/png',
            purpose: 'maskable',
          },
        ],
      },
      workbox: {
        globPatterns: ['**/*.{js,css,html,ico,png,svg}'],
        navigateFallbackDenylist: [/^\/v1\//, /^\/health/, /^\/dashboard/, /^\/api\//],
      },
    }),
  ],
  build: {
    outDir: '../src/alp/server/static',
    emptyOutDir: true,
    // Preserve the Vite 6 browser baseline for existing desktop webviews.
    target: ['es2020', 'edge88', 'firefox78', 'chrome87', 'safari14'],
    rolldownOptions: {
      output: {
        codeSplitting: {
          groups: [
            // use-sync-external-store (zustand, Base UI) and the transpiler's helpers are
            // shared by the shell and the lazy pages. A group of their own keeps them out of
            // `charts`, which would otherwise capture them as recharts dependencies and load
            // recharts with the first screen.
            {
              name: 'react',
              test: /node_modules[\\/](react|react-dom|use-sync-external-store)[\\/]/,
            },
            { name: 'helpers', test: /@oxc-project\+runtime/ },
            {
              name: 'markdown',
              test: /node_modules[\\/](react-markdown|rehype-highlight|remark-gfm)[\\/]/,
            },
            { name: 'charts', test: /node_modules[\\/]recharts[\\/]/ },
            { name: 'router', test: /node_modules[\\/]react-router[\\/]/ },
            // The interface text in seven languages, about 1 MB. Its own file keeps the
            // app's main chunk under the 2 MiB that the service worker precaches.
            { name: 'translations', test: /[\\/]src[\\/]locales[\\/]/ },
          ],
        },
      },
    },
  },
  server: {
    port: 5173,
    proxy: {
      // ws: true is required for the /v1/agents/events WebSocket. Without it
      // Vite proxies the HTTP request but not the upgrade, so the socket never
      // opens — no error, no close event, just silence — and every live agent
      // view sits empty in dev while working in a production build.
      '/v1': apiProxy(apiTarget, apiState, { ws: true }),
      '/health': apiProxy(apiTarget, apiState),
      '/api': apiProxy(apiTarget, apiState),
    },
  },
});
