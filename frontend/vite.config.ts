import { fileURLToPath } from "node:url"
import tailwindcss from "@tailwindcss/vite"
import react from "@vitejs/plugin-react"
import { defineConfig } from "vite"

const fastapi = "http://127.0.0.1:8080"

export default defineConfig({
  plugins: [react(), tailwindcss()],
  base: "/frontend/",
  resolve: { alias: { "@": fileURLToPath(new URL("./src", import.meta.url)) } },
  build: {
    outDir: "../static/frontend",
    emptyOutDir: true,
  },
  server: {
    proxy: {
      "/chat": fastapi,
      "/models": fastapi,
      "/sessions": fastapi,
      "/voice": fastapi,
      "/trace-object.png": fastapi,
    },
  },
})
