import { defineConfig } from 'vite';
import vue from '@vitejs/plugin-vue';
import { apiPath, createWebServer } from './server.mjs';

const management = process.env.WEB_API_UPSTREAM || 'http://127.0.0.1:8001';
const query = process.env.WEB_QUERY_UPSTREAM || process.env.WEB_API_UPSTREAM || 'http://127.0.0.1:8000';

export default defineConfig({
  plugins: [vue(), {
    name: 'tracemind-api-gateway',
    async configureServer(server) {
      const proxy = await createWebServer({apiOnly: true, upstream: management, queryUpstream: query});
      server.middlewares.use((request, response, next) => {
        if (apiPath((request.url || '/').split('?')[0])) proxy.emit('request', request, response);
        else next();
      });
    },
  }],
  base: '/',
  server: { port: 5173, strictPort: true },
  build: {
    target: 'es2022', cssCodeSplit: false, sourcemap: false,
  },
});
