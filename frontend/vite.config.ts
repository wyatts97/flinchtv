import { defineConfig, type Plugin } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'
import { readdir, readFile, writeFile } from 'node:fs/promises'
import path from 'node:path'
import { promisify } from 'node:util'
import { brotliCompress, constants, gzip } from 'node:zlib'

const backend = process.env.FLINCHTV_BACKEND ?? 'http://127.0.0.1:8730'

const COMPRESSIBLE = /\.(?:js|css|html|svg|webmanifest)$/
// Smaller than this and the saving does not outweigh the header.
const COMPRESS_MIN_BYTES = 1024

/**
 * Writes a `.br` and a `.gz` beside every text file of the build, for the
 * backend to hand out as they are (see `app/static_files.py`). Done here
 * because the hardest setting takes seconds, which no request should wait for.
 */
function precompress(): Plugin {
  let outDir = ''
  return {
    name: 'flinchtv:precompress',
    apply: 'build',
    configResolved(config) {
      outDir = path.resolve(config.root, config.build.outDir)
    },
    async closeBundle() {
      const files = await readdir(outDir, { recursive: true })
      await Promise.all(
        files
          .filter((file) => COMPRESSIBLE.test(file))
          .map(async (file) => {
            const name = path.join(outDir, file)
            const source = await readFile(name)
            if (source.length < COMPRESS_MIN_BYTES) return
            const [br, gz] = await Promise.all([
              promisify(brotliCompress)(source, {
                params: {
                  [constants.BROTLI_PARAM_QUALITY]: constants.BROTLI_MAX_QUALITY,
                  [constants.BROTLI_PARAM_SIZE_HINT]: source.length,
                },
              }),
              promisify(gzip)(source, { level: 9 }),
            ])
            await Promise.all([writeFile(`${name}.br`, br), writeFile(`${name}.gz`, gz)])
          }),
      )
    },
  }
}

/**
 * Asks for the font with the page rather than once the stylesheet has arrived
 * and something needs it, so text settles into Inter sooner.
 */
function preloadFont(): Plugin {
  return {
    name: 'flinchtv:preload-font',
    apply: 'build',
    transformIndexHtml: {
      order: 'post',
      handler(_html, { bundle }) {
        const font = Object.keys(bundle ?? {}).find((file) => /inter-latin-wght-normal-.*\.woff2$/.test(file))
        if (!font) return []
        return [
          {
            tag: 'link',
            attrs: { rel: 'preload', as: 'font', type: 'font/woff2', crossorigin: '', href: `/${font}` },
            injectTo: 'head',
          },
        ]
      },
    },
  }
}

export default defineConfig({
  plugins: [react(), tailwindcss(), preloadFont(), precompress()],
  resolve: {
    alias: { '@': path.resolve(import.meta.dirname, 'src') },
  },
  server: {
    port: 5173,
    proxy: {
      '/api': { target: backend, changeOrigin: true },
      '/tuner': { target: backend, changeOrigin: true },
      '/hls': { target: backend, changeOrigin: true },
      '/stream': { target: backend, changeOrigin: true },
      '/vod': { target: backend, changeOrigin: true },
      '/eventsub': { target: backend, changeOrigin: true },
    },
  },
  build: {
    outDir: 'dist',
    sourcemap: false,
    chunkSizeWarningLimit: 900,
    // What Tailwind 4's stylesheet already needs; an older browser could run
    // the script but not draw the page.
    target: ['es2022', 'chrome111', 'safari16.4', 'firefox128'],
    rolldownOptions: {
      output: {
        // Libraries change far less often than the app, so an update leaves
        // them in the browser's cache.
        codeSplitting: {
          // Each group also takes in what its packages import, so react comes
          // first or it would end up inside the icons.
          groups: [
            {
              name: 'vendor',
              test: /[\\/]node_modules[\\/](?:react|react-dom|react-router|react-router-dom|scheduler|@tanstack)[\\/]/,
              priority: 30,
            },
            { name: 'icons', test: /[\\/]node_modules[\\/]lucide-react[\\/]/, priority: 20 },
            { name: 'hls', test: /[\\/]node_modules[\\/]hls\.js[\\/]/, priority: 10 },
          ],
        },
      },
    },
  },
})
