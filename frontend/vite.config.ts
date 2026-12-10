import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In dev the console talks to the gateway through this proxy, same as nginx does in docker.
const target = process.env.GATEWAY_URL ?? "http://localhost:8000";

export default defineConfig({
  plugins: [react()],
  server: {
    port: 5173,
    proxy: {
      "/v1": target,
      "/admin": target,
    },
  },
});
