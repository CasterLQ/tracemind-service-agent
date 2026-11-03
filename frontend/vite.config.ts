import { defineConfig } from 'vite';
import vue from '@vitejs/plugin-vue';

export default defineConfig({
  plugins: [vue()],
  base: '/',
  server: { port: 5173, strictPort: true, proxy: {
    '/api': 'http://127.0.0.1:8000', '/health': 'http://127.0.0.1:8000',
  } },
  build: {
    target: 'es2022', cssCodeSplit: false, sourcemap: false,
    rollupOptions: { output: {
      entryFileNames: 'assets/workbench.js',
      chunkFileNames: 'assets/workbench-[name].js',
      assetFileNames: 'assets/workbench[extname]',
      codeSplitting: false,
    } },
  },
});
