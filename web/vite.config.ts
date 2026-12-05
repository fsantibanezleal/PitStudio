import { reactRouter } from "@react-router/dev/vite";
import { defineConfig } from "vite";
import { accessDigest, buildInfo } from "./build-info.ts";

export default defineConfig({
  // Must match the router basename (react-router.config.ts); every asset URL derives from it.
  base: process.env.BASE_PATH ?? "/",
  plugins: [reactRouter()],
  // The prerender requests of `react-router build` go to this preview server. Bound to `localhost`, Node tries ::1 and 127.0.0.1 and a request
  // sometimes fails with an AggregateError (ETIMEDOUT, ECONNREFUSED) and an empty message (4 of 400 requests on 2026-12-03, 0 of 400 on
  // 127.0.0.1); the address is fixed, FR-018-97.
  preview: { host: "127.0.0.1" },
  resolve: { tsconfigPaths: true },
  define: {
    __BUILD_INFO__: JSON.stringify(buildInfo()),
    // Only the SHA-256 of the demo passphrase reaches the bundle. No ACCESS_PASSPHRASE → the gate is off.
    __ACCESS_DIGEST__: JSON.stringify(accessDigest(process.env.ACCESS_PASSPHRASE)),
  },
});
