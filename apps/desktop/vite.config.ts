import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { fileURLToPath } from "node:url";

const web = fileURLToPath(new URL("../web", import.meta.url));

export default defineConfig({
  publicDir: fileURLToPath(new URL("../web/public", import.meta.url)),
  plugins: [react()],
  resolve: {
    alias: {
      "@web": web,
      "@shared": fileURLToPath(new URL("../web/lib", import.meta.url)),
      "next/image": fileURLToPath(new URL("./src/shims/next-image.tsx", import.meta.url)),
    },
  },
  define: {
    "process.env.NEXT_PUBLIC_MERCURIVOPS_API": JSON.stringify(process.env.MERCURIVOPS_DESKTOP_API || "http://127.0.0.1:8100"),
  },
  server: {
    port: 5173,
    strictPort: true,
    fs: { allow: [fileURLToPath(new URL("..", import.meta.url)), fileURLToPath(new URL("../..", import.meta.url))] },
  },
  build: { outDir: "dist", emptyOutDir: true },
});
