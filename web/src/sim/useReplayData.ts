import { useEffect, useState } from "react";
import { loadReplayData, type ReplayData } from "./loadReplay";
import type { ReplayManifest } from "./replay";

export type ReplayStatus = "idle" | "loading" | "ready" | "failed";

export interface ReplayDataState {
  status: ReplayStatus;
  data: ReplayData | null;
  /** the one line that says why a replay is not drawn, when it failed */
  detail?: string;
}

/**
 * The data of one replay. Nothing is requested while `active` is false; once it is true the shards are read once (FR-018-96). A replay
 * that fails (schema, size, digest, a path that leaves its folder) holds no data and says why.
 */
export function useReplayData(
  ref: { url: string; manifest: ReplayManifest },
  active: boolean,
  fetchImpl?: typeof fetch,
): ReplayDataState {
  const [state, setState] = useState<ReplayDataState>({ status: "idle", data: null });
  const { url, manifest } = ref;
  // biome-ignore lint/correctness/useExhaustiveDependencies: `status` is read to start once; setting it must not restart the effect
  useEffect(() => {
    if (!active || state.status !== "idle") return;
    const controller = new AbortController();
    setState({ status: "loading", data: null });
    loadReplayData(url, manifest, controller.signal, fetchImpl)
      .then((data) => {
        if (!controller.signal.aborted) setState({ status: "ready", data });
      })
      .catch((e: unknown) => {
        if (!controller.signal.aborted)
          setState({ status: "failed", data: null, detail: e instanceof Error ? e.message : "failed" });
      });
    return () => controller.abort();
  }, [active, url, manifest, fetchImpl]);
  return state;
}
