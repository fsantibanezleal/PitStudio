import { lazy, Suspense, useEffect, useState } from "react";
import { type GalleryModel, readGallery } from "./galleryIndex";
import { useWebManifest } from "./manifest";

const SdgGallery = lazy(() => import("./SdgGallery").then((m) => ({ default: m.SdgGallery })));

/**
 * The gallery of a published run, when the run has a gallery index among its published artefacts: the index is read once (a file that
 * is missing or fails validation is no gallery) and the gallery code is its own chunk (NFR-018-02).
 */
export function RunGallery({ runId }: { runId: string }) {
  const manifest = useWebManifest();
  const index = manifest.artefacts.find((a) => a.run_id === runId && a.id.endsWith("-gallery-index"));
  const path = index?.path;
  const [gallery, setGallery] = useState<GalleryModel | null>(null);
  useEffect(() => {
    if (!path) return;
    const controller = new AbortController();
    void fetch(`${import.meta.env.BASE_URL}${path}`, { signal: controller.signal })
      .then((res) => (res.ok ? res.json() : null))
      .then((raw) => {
        if (!controller.signal.aborted) setGallery(readGallery(raw));
      })
      .catch(() => {});
    return () => controller.abort();
  }, [path]);
  if (!gallery) return null;
  return (
    <Suspense fallback={null}>
      <SdgGallery gallery={gallery} artefacts={manifest.artefacts.filter((a) => a.run_id === runId)} />
    </Suspense>
  );
}
