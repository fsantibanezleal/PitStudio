// Runner of the golden-set parity checks of the browser models (`*.parity.ts`): they need the real model files and the golden bundles of the data
// root, so `pnpm test` (src/**/*.test.ts) never collects them. Run from web/:
//   PARITY_ENGINE=detector PARITY_GOLDEN=<bundle>.json PARITY_MODEL=<file>.onnx PARITY_OUT=<record>.json \
//     pnpm exec vitest run -c src/engines/ml/prodcheck/vitest.config.ts
import { fileURLToPath } from "node:url";
import { defineConfig } from "vitest/config";

export default defineConfig({
  root: fileURLToPath(new URL("../../../../", import.meta.url)),
  resolve: { tsconfigPaths: true },
  test: {
    environment: "node",
    include: ["src/engines/ml/prodcheck/*.parity.ts"],
    testTimeout: 7_200_000,
    hookTimeout: 120_000,
    fileParallelism: false,
  },
});
