import vue from "@vitejs/plugin-vue";
import { defineConfig } from "vite";

export default defineConfig({
  plugins: [vue()],
  // Relative asset URLs, so the build can be served under any path.
  base: "./",
  // matrix-js-sdk is large; the crypto WASM is only loaded if encryption is used.
  build: { chunkSizeWarningLimit: 1500 },
});
