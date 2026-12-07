// The gallery index of a published run (`gallery-index.json`, kind `sdg-gallery`; written by the B2 gallery builder): the sheets of
// annotated thumbnails with their class, arm and tile counts, and the producer of the frames. A document that fails any check is
// nothing published (ADR-0040): the page then shows no gallery.

export interface GallerySheet {
  file: string;
  arm: string;
  className: string;
  tiles: number;
  bytes: number;
}

export interface GalleryModel {
  thumbnailCount: number;
  sheets: GallerySheet[];
  arms: string[];
  columns: number;
  tile: { width: number; height: number };
  /** "NVIDIA Isaac Sim 6.1.0.0 · Replicator (omni.replicator.core 1.13.36)". */
  producer: string;
  simToReal: string;
  classesWithoutInstance: string[];
}

const MAX_SHEETS = 64;
const FILE = /^[A-Za-z0-9_.-]{1,120}\.webp$/;
const text = (v: unknown, max = 200): v is string => typeof v === "string" && v.length > 0 && v.length <= max;
const count = (v: unknown, max = 1e7): v is number =>
  Number.isInteger(v) && (v as number) >= 0 && (v as number) <= max;

export function readGallery(raw: unknown): GalleryModel | null {
  if (typeof raw !== "object" || raw === null || Array.isArray(raw)) return null;
  const r = raw as Record<string, unknown>;
  if (r.kind !== "sdg-gallery") return null;
  const producer = r.producer as Record<string, unknown> | undefined;
  if (!producer || !text(producer.application) || !text(producer.version) || !text(producer.synthetic_data)) {
    return null;
  }
  const tilePx = r.tile_px;
  if (
    !Array.isArray(tilePx) ||
    tilePx.length !== 2 ||
    !tilePx.every((n) => Number.isInteger(n) && n > 0 && n <= 4096)
  ) {
    return null;
  }
  if (!Number.isInteger(r.columns) || (r.columns as number) < 1 || (r.columns as number) > 64) return null;
  if (!Array.isArray(r.sheets) || r.sheets.length === 0 || r.sheets.length > MAX_SHEETS) return null;
  if (!count(r.thumbnail_count) || !text(r.sim_to_real, 60)) return null;
  const sheets: GallerySheet[] = [];
  for (const s of r.sheets as unknown[]) {
    if (typeof s !== "object" || s === null) return null;
    const o = s as Record<string, unknown>;
    if (!text(o.file, 120) || !FILE.test(o.file) || !text(o.arm, 40) || !text(o.class_name, 60)) return null;
    if (!count(o.tiles, 4096) || !count(o.bytes, 1e9)) return null;
    sheets.push({ file: o.file, arm: o.arm, className: o.class_name, tiles: o.tiles, bytes: o.bytes });
  }
  const without = Array.isArray(r.classes_without_instance)
    ? r.classes_without_instance.filter((c): c is string => text(c, 60))
    : [];
  return {
    thumbnailCount: r.thumbnail_count,
    sheets,
    arms: [...new Set(sheets.map((s) => s.arm))],
    columns: r.columns as number,
    tile: { width: tilePx[0] as number, height: tilePx[1] as number },
    producer: `${producer.application} ${producer.version} · ${producer.synthetic_data}`,
    simToReal: r.sim_to_real,
    classesWithoutInstance: without,
  };
}
