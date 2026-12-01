// T-018-116 [red] · FR-018-92: the image gallery of the published B2 run. The run 20261201T051646Z-b2-sdg-gallery holds 296 annotated
// thumbnails in 8 sheets (4 classes x 2 arms) with a gallery index; the Published results of B2 show the sheets, lazy-loaded, with the
// Isaac Sim Replicator producer label and the honesty label (calibrated synthetic, sim-to-real not measured).
// The sheet is 2560 x 922 px: 8 columns of 320 px, a 22 px header strip (the producer default header_px) and 5 rows of 180 px.
// Oracles: the counts of the published index (296 thumbnails, 8 sheets, 37 per sheet, 8 columns, tiles 320 x 180 px: read from the
// run's own gallery-index.json by hand), the owner's label requirement of 2026-12-01.
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { act, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { renderApp } from "~/test-support/render";
import { readGallery } from "./galleryIndex";
import { SdgGallery } from "./SdgGallery";
import type { ArtefactRecord } from "./types";

const RUN = "20261201T051646Z-b2-sdg-gallery";
const real = JSON.parse(
  readFileSync(join(process.cwd(), "public", "assets", RUN, "gallery-index.json"), "utf8"),
) as Record<string, unknown>;

function sheetArtefacts(): ArtefactRecord[] {
  return (real.sheets as Array<{ file: string; bytes: number }>).map(
    (s) =>
      ({
        id: `b2-${s.file}`,
        run_id: RUN,
        git_sha: "a".repeat(40),
        path: `assets/${RUN}/${s.file}`,
        bytes: s.bytes,
        sha256: "1".repeat(64),
        kind: "image",
        producer: { tool: "pitstudio", stage: { id: "s05_synthesize" } },
        inputs: [],
        cases: ["B2"],
        lane: "static",
      }) as unknown as ArtefactRecord,
  );
}

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("FR-018-92 · readGallery", () => {
  it("FR-018-92 · reads the published index: 296 thumbnails in 8 sheets of 37, 8 columns, 320 x 180 tiles", () => {
    const g = readGallery(real);
    expect(g).not.toBeNull();
    expect(g?.thumbnailCount).toBe(296);
    expect(g?.sheets).toHaveLength(8);
    expect(g?.sheets.every((s) => s.tiles === 37)).toBe(true);
    expect(g?.columns).toBe(8);
    expect(g?.tile).toEqual({ width: 320, height: 180 });
    expect(g?.simToReal).toBe("not measured");
    expect(g?.producer).toBe("NVIDIA Isaac Sim 6.1.0.0 · Replicator (omni.replicator.core 1.13.36)");
    expect(g?.arms).toEqual(["structured", "unstructured"]);
  });

  it("FR-018-92 · a document that is not a gallery index, or lacks a producer or a sheet list, is nothing", () => {
    for (const bad of [
      null,
      [],
      "x",
      {},
      { ...real, kind: "other" },
      { ...real, sheets: "no" },
      { ...real, producer: {} },
      { ...real, sheets: [{ file: "../x.webp", arm: "structured", class_name: "a", tiles: 1, bytes: 1 }] },
      { ...real, sheets: [{ file: "a.webp", arm: "structured", class_name: "a", tiles: -1, bytes: 1 }] },
      { ...real, tile_px: [0, 0] },
    ]) {
      expect(readGallery(bad)).toBeNull();
    }
  });
});

describe("FR-018-92 · SdgGallery", () => {
  it("FR-018-92 · shows one figure per sheet, lazy: no image bytes are requested before the sheet nears the viewport", async () => {
    const observed: Element[] = [];
    let fire: ((entries: Array<{ isIntersecting: boolean }>) => void) | null = null;
    class FakeObserver {
      constructor(cb: (e: Array<{ isIntersecting: boolean }>) => void) {
        fire = cb;
      }
      observe(el: Element) {
        observed.push(el);
      }
      disconnect() {}
      unobserve() {}
    }
    vi.stubGlobal("IntersectionObserver", FakeObserver);
    const { container } = await renderApp(
      <SdgGallery gallery={readGallery(real)} artefacts={sheetArtefacts()} />,
    );
    const figures = container.querySelectorAll("figure[data-sheet]");
    expect(figures).toHaveLength(8);
    expect(container.querySelectorAll("img[src]")).toHaveLength(0);
    expect(observed.length).toBeGreaterThan(0);
    await act(async () => {
      fire?.([{ isIntersecting: true }]);
    });
    const imgs = [...container.querySelectorAll("img[src]")];
    expect(imgs.length).toBeGreaterThan(0);
    expect(imgs[0]?.getAttribute("src")).toMatch(
      new RegExp(`assets/${RUN}/gallery-(structured|unstructured)-[a-z_]+\\.webp$`),
    );
    expect(imgs[0]?.getAttribute("width")).toBe("2560");
    expect(imgs[0]?.getAttribute("height")).toBe("922");
  });

  it("FR-018-92 · carries the Isaac Sim Replicator producer label and the honesty label in place, in English", async () => {
    await renderApp(<SdgGallery gallery={readGallery(real)} artefacts={sheetArtefacts()} />);
    const region = screen.getByTestId("sdg-gallery");
    expect(region.textContent).toContain("Rendered with NVIDIA Isaac Sim 6.1.0.0");
    expect(region.textContent).toContain("Replicator (omni.replicator.core 1.13.36)");
    expect(region.textContent).toContain("calibrated synthetic");
    expect(region.textContent).toContain("sim-to-real not measured");
    expect(region.textContent).toContain("296");
    expect(within(region).getAllByRole("heading").length).toBeGreaterThan(0);
  });

  it("FR-018-92 · and in Spanish", async () => {
    await renderApp(<SdgGallery gallery={readGallery(real)} artefacts={sheetArtefacts()} />, { lang: "es" });
    const region = screen.getByTestId("sdg-gallery");
    expect(region.textContent).toContain("Renderizado con NVIDIA Isaac Sim 6.1.0.0");
    expect(region.textContent).toContain("sintético calibrado");
    expect(region.textContent).toContain("sim-a-real no medido");
  });

  it("FR-018-92 · every sheet has an alt text with its class, arm and count", async () => {
    vi.stubGlobal("IntersectionObserver", undefined);
    const { container } = await renderApp(
      <SdgGallery gallery={readGallery(real)} artefacts={sheetArtefacts()} />,
    );
    const alt = container
      .querySelector("figure[data-sheet='gallery-structured-haul_truck.webp'] img")
      ?.getAttribute("alt");
    expect(alt).toContain("haul_truck");
    expect(alt).toContain("structured");
    expect(alt).toContain("37");
  });

  it("FR-018-92 · a sheet that no published artefact backs is not shown (nothing is invented), and no gallery means no region", async () => {
    const only = sheetArtefacts().slice(0, 3);
    const { container } = await renderApp(<SdgGallery gallery={readGallery(real)} artefacts={only} />);
    expect(container.querySelectorAll("figure[data-sheet]")).toHaveLength(3);
    const none = await renderApp(<SdgGallery gallery={null} artefacts={only} />);
    expect(none.container.querySelector("[data-testid='sdg-gallery']")).toBeNull();
  });
});
