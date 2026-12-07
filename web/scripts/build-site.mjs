// The site build: stage results, build the studio index, `react-router build` (retried when its prerender fails for a transport reason,
// see build-retry.mjs) and the post-build layout and budget check. `pnpm run build` runs this file.
import { spawnSync } from "node:child_process";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { isTransientPrerenderFailure } from "./build-retry.mjs";

const WEB = resolve(fileURLToPath(new URL("..", import.meta.url)));
const ATTEMPTS = 3;

function node(args, capture = false) {
  const run = spawnSync(process.execPath, args, {
    cwd: WEB,
    encoding: "utf8",
    stdio: capture ? ["inherit", "pipe", "pipe"] : "inherit",
    maxBuffer: 256 * 1024 * 1024,
  });
  if (capture) {
    process.stdout.write(run.stdout ?? "");
    process.stderr.write(run.stderr ?? "");
  }
  return { status: run.status ?? 1, output: `${run.stdout ?? ""}\n${run.stderr ?? ""}` };
}

function step(args) {
  const r = node(args);
  if (r.status !== 0) process.exit(r.status);
}

step(["scripts/stage-results.mjs"]);
step(["scripts/build-studio-index.mjs"]);

const routerBin = resolve(WEB, "node_modules", "@react-router", "dev", "bin.cjs");
for (let attempt = 1; attempt <= ATTEMPTS; attempt++) {
  const r = node([routerBin, "build"], true);
  if (r.status === 0) break;
  if (attempt === ATTEMPTS || !isTransientPrerenderFailure(r.output)) process.exit(r.status);
  console.error(
    `build-site: the prerender failed for a transport reason; attempt ${attempt + 1} of ${ATTEMPTS}`,
  );
}
step(["scripts/postbuild.mjs"]);
