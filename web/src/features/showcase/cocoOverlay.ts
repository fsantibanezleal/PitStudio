// A published run's recorded predictions as the frame viewer draws them (FR-018-103): a COCO instances file (the frames and the ground truth) and a COCO
// results file (the model's boxes with a score and, for a segmentation model, the polygons of its masks). The pair is read whole or not at all: any
// element that breaks a rule makes the whole run nothing (ADR-0040), so the viewer never draws a box it cannot trust.

/** bbox in COCO order: x, y, width, height, in pixels of the frame. */
export type Bbox = [number, number, number, number];

export interface OverlayImage {
  id: number;
  fileName: string;
  url: string;
  width: number;
  height: number;
}

export interface OverlayBox {
  categoryId: number;
  category: string;
  bbox: Bbox;
  /** absent for ground truth */
  score?: number;
  /** polygons of the mask, flat x, y pairs in pixels */
  polygons?: number[][];
}

export interface OverlayRun {
  images: OverlayImage[];
  categories: Array<{ id: number; name: string }>;
  truth: Map<number, OverlayBox[]>;
  predictions: Map<number, OverlayBox[]>;
}

const REL =
  /^[A-Za-z0-9_]([A-Za-z0-9._-]{0,98}[A-Za-z0-9_])?(\/[A-Za-z0-9_]([A-Za-z0-9._-]{0,98}[A-Za-z0-9_])?){0,15}$/;
const MAX_IMAGES = 50_000;
const MAX_BOXES = 1_000_000;
const MAX_PX = 8192.5;
const num = (n: unknown): n is number => typeof n === "number" && Number.isFinite(n);
const id = (n: unknown): n is number =>
  typeof n === "number" && Number.isInteger(n) && n >= 1 && n <= 2147483647;
const obj = (v: unknown): v is Record<string, unknown> =>
  typeof v === "object" && v !== null && !Array.isArray(v);

function bboxOf(v: unknown): Bbox | null {
  if (!Array.isArray(v) || v.length !== 4 || !v.every(num)) return null;
  const [x, y, w, h] = v as number[];
  if ((x as number) < -0.5 || (y as number) < -0.5 || (w as number) < 0 || (h as number) < 0) return null;
  if ((x as number) + (w as number) > MAX_PX || (y as number) + (h as number) > MAX_PX) return null;
  return [x as number, y as number, w as number, h as number];
}

/** Polygons of a mask: a list of flat coordinate lists of at least three points, each inside the frame; undefined when there are none. */
function polygonsOf(v: unknown): number[][] | undefined | null {
  if (v === undefined) return undefined;
  if (!Array.isArray(v) || v.length === 0 || v.length > 64) return null;
  for (const p of v) {
    if (!Array.isArray(p) || p.length < 6 || p.length % 2 !== 0 || p.length > 8192) return null;
    if (!p.every((c) => num(c) && c >= -0.5 && c <= MAX_PX)) return null;
  }
  return v as number[][];
}

/**
 * The run of an instances file and a results file, or null when either breaks a rule. `folder` is the URL of the run folder (the frames are named
 * relative to it).
 */
export function readOverlayRun(instances: unknown, results: unknown, folder: string): OverlayRun | null {
  if (!obj(instances) || !Array.isArray(results)) return null;
  const { images, categories, annotations } = instances;
  if (!Array.isArray(images) || images.length === 0 || images.length > MAX_IMAGES) return null;
  if (!Array.isArray(categories) || categories.length === 0 || categories.length > 64) return null;
  if (!Array.isArray(annotations) || annotations.length > MAX_BOXES || results.length > MAX_BOXES)
    return null;
  const cats = new Map<number, string>();
  for (const c of categories) {
    if (!obj(c) || !id(c.id) || typeof c.name !== "string" || c.name.length === 0 || c.name.length > 60)
      return null;
    cats.set(c.id, c.name);
  }
  const outImages: OverlayImage[] = [];
  const sizes = new Map<number, OverlayImage>();
  for (const im of images) {
    if (!obj(im) || !id(im.id) || sizes.has(im.id)) return null;
    if (typeof im.file_name !== "string" || !REL.test(im.file_name) || im.file_name.includes(".."))
      return null;
    if (!id(im.width) || !id(im.height) || im.width > 8192 || im.height > 8192) return null;
    const image = {
      id: im.id,
      fileName: im.file_name,
      url: `${folder}${im.file_name}`,
      width: im.width,
      height: im.height,
    };
    outImages.push(image);
    sizes.set(im.id, image);
  }
  const truth = new Map<number, OverlayBox[]>();
  for (const a of annotations) {
    if (
      !obj(a) ||
      !id(a.image_id) ||
      !sizes.has(a.image_id) ||
      !id(a.category_id) ||
      !cats.has(a.category_id)
    )
      return null;
    const bbox = bboxOf(a.bbox);
    const polygons = polygonsOf(a.segmentation);
    if (!bbox || polygons === null) return null;
    const list = truth.get(a.image_id) ?? [];
    list.push({
      categoryId: a.category_id,
      category: cats.get(a.category_id) as string,
      bbox,
      ...(polygons ? { polygons } : {}),
    });
    truth.set(a.image_id, list);
  }
  const predictions = new Map<number, OverlayBox[]>();
  for (const r of results) {
    if (
      !obj(r) ||
      !id(r.image_id) ||
      !sizes.has(r.image_id) ||
      !id(r.category_id) ||
      !cats.has(r.category_id)
    )
      return null;
    if (!num(r.score) || r.score < 0 || r.score > 1) return null;
    const bbox = bboxOf(r.bbox);
    const polygons = polygonsOf(r.segmentation);
    if (!bbox || polygons === null) return null;
    const list = predictions.get(r.image_id) ?? [];
    list.push({
      categoryId: r.category_id,
      category: cats.get(r.category_id) as string,
      bbox,
      score: r.score,
      ...(polygons ? { polygons } : {}),
    });
    predictions.set(r.image_id, list);
  }
  return {
    images: outImages,
    categories: [...cats].map(([i, name]) => ({ id: i, name })),
    truth,
    predictions,
  };
}

// colour-blind safe categorical colours (Okabe and Ito); the class name is always written beside the box, so colour is never the only cue
const PALETTE = ["#E69F00", "#56B4E9", "#009E73", "#F0E442", "#0072B2", "#D55E00", "#CC79A7", "#999999"];

/** The colour of a class: the same class always has the same colour. */
export function categoryColour(categoryId: number): string {
  return PALETTE[(Math.max(categoryId, 1) - 1) % PALETTE.length] as string;
}

/** "haul_truck 0.92", or the class alone for ground truth. */
export function boxLabel(b: OverlayBox): string {
  return b.score === undefined ? b.category : `${b.category} ${b.score.toFixed(2)}`;
}
