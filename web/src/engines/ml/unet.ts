// Feed, decoder and display of the `unet` engine (D1, spec 012 FR-012-19 and FR-012-20; FR-018-57). The ORT-web session lives in ort.ts; this module is the part
// that does not need it: the u8 -> float32 lookup tables that equal the training normalisation, the HWC -> CHW tensor, the class map and the decoder of
// FR-012-19 (4-connected interior components of at least 4 pixels as markers, marker-controlled watershed on the boundary probability inside the predicted
// foreground), whose flooding and fragment sizes are the `watershed` engine's.
import { segment } from "../watershed";
import type { SessionLike, TensorLike } from "./ort";

export const UNET_TILE = 512;
export const MIN_SEED_AREA = 4;

const MEAN = [0.485, 0.456, 0.406].map(Math.fround);
const STD = [0.229, 0.224, 0.225].map(Math.fround);

/** Per channel and byte: float32((float32(i) / float32(255) - mean_c) / std_c), the `normalise` of spec 012 for a u8 value. */
export const UNET_TABLES: readonly Float32Array[] = [0, 1, 2].map((c) =>
  Float32Array.from({ length: 256 }, (_, i) => {
    const unit = Math.fround(i / 255);
    return Math.fround(Math.fround(unit - (MEAN[c] as number)) / (STD[c] as number));
  }),
);

/** HWC uint8 -> CHW float32 `image` data (one tile): out[c * rows * cols + y * cols + x] = UNET_TABLES[c][tile[(y * cols + x) * 3 + c]]. */
export function tileToInput(tile: Uint8Array, rows: number, cols: number): Float32Array {
  if (!Number.isInteger(rows) || rows < 1 || !Number.isInteger(cols) || cols < 1)
    throw new RangeError("rows and cols must be positive integers");
  if (tile.length !== rows * cols * 3)
    throw new RangeError(`the tile holds ${tile.length} bytes, ${rows} x ${cols} x 3 = ${rows * cols * 3} expected`);
  const plane = rows * cols;
  const out = new Float32Array(3 * plane);
  const [t0, t1, t2] = UNET_TABLES as [Float32Array, Float32Array, Float32Array];
  for (let i = 0; i < plane; i++) {
    const p = 3 * i;
    out[i] = t0[tile[p] as number] as number;
    out[plane + i] = t1[tile[p + 1] as number] as number;
    out[2 * plane + i] = t2[tile[p + 2] as number] as number;
  }
  return out;
}

function checkScores(scores: Float32Array, rows: number, cols: number): number {
  if (!Number.isInteger(rows) || rows < 1 || !Number.isInteger(cols) || cols < 1)
    throw new RangeError("rows and cols must be positive integers");
  const n = rows * cols;
  if (scores.length !== 3 * n) throw new RangeError(`the scores hold ${scores.length} values, 3 x ${rows} x ${cols} expected`);
  return n;
}

/** Arg-max class per pixel: 0 background, 1 interior, 2 boundary; ties go to the lowest class. */
export function classMap(scores: Float32Array, rows: number, cols: number): Uint8Array {
  const n = checkScores(scores, rows, cols);
  const out = new Uint8Array(n);
  for (let i = 0; i < n; i++) {
    let best = scores[i] as number;
    let cls = 0;
    const s1 = scores[n + i] as number;
    if (s1 > best) {
      best = s1;
      cls = 1;
    }
    if ((scores[2 * n + i] as number) > best) cls = 2;
    out[i] = cls;
  }
  return out;
}

export interface Decoded {
  /** Instance ids 1..instanceCount, 0 = unassigned, at the tile resolution. */
  labels: Int32Array;
  instanceCount: number;
  /** 1 where the predicted class is interior or boundary. */
  foreground: Uint8Array;
  /** The fragment-size fit of the `watershed` engine, in pixels of the tile (no metre scale is known for the photos). */
  status: "fit" | "no-fit";
  x50_px?: number;
  x80_px?: number;
}

/** Markers: the 4-connected components of interior pixels with at least MIN_SEED_AREA pixels, numbered in raster order of their first pixel. */
function seedMarkers(classes: Uint8Array, rows: number, cols: number): { markers: Int32Array; count: number } {
  const n = rows * cols;
  const markers = new Int32Array(n);
  const seen = new Uint8Array(n);
  const stack = new Int32Array(n);
  let count = 0;
  for (let start = 0; start < n; start++) {
    if (classes[start] !== 1 || seen[start]) continue;
    let top = 0;
    let size = 0;
    stack[top++] = start;
    seen[start] = 1;
    const members: number[] = [];
    while (top > 0) {
      const i = stack[--top] as number;
      members.push(i);
      size++;
      const y = (i / cols) | 0;
      const x = i - y * cols;
      if (y > 0 && classes[i - cols] === 1 && !seen[i - cols]) (seen[i - cols] = 1), (stack[top++] = i - cols);
      if (y < rows - 1 && classes[i + cols] === 1 && !seen[i + cols]) (seen[i + cols] = 1), (stack[top++] = i + cols);
      if (x > 0 && classes[i - 1] === 1 && !seen[i - 1]) (seen[i - 1] = 1), (stack[top++] = i - 1);
      if (x < cols - 1 && classes[i + 1] === 1 && !seen[i + 1]) (seen[i + 1] = 1), (stack[top++] = i + 1);
    }
    if (size >= MIN_SEED_AREA) {
      count++;
      for (const i of members) markers[i] = count;
    }
  }
  return { markers, count };
}

/** FR-012-19 on class scores [3, rows, cols] (background, interior, boundary): the same label map as the Python decoder. */
export function decodeInstances(scores: Float32Array, rows: number, cols: number): Decoded {
  const n = checkScores(scores, rows, cols);
  const classes = classMap(scores, rows, cols);
  const foreground = new Uint8Array(n);
  for (let i = 0; i < n; i++) foreground[i] = classes[i] === 0 ? 0 : 1;
  const { markers, count } = seedMarkers(classes, rows, cols);
  if (count === 0) return { labels: new Int32Array(n), instanceCount: 0, foreground, status: "no-fit" };
  const flooded = segment({
    rows,
    cols,
    elevation: scores.subarray(2 * n, 3 * n),
    markers,
    mask: foreground,
    pixel_size_m: 1,
    min_area_px: MIN_SEED_AREA,
  });
  return {
    labels: flooded.labels,
    instanceCount: flooded.instance_count,
    foreground,
    status: flooded.status,
    ...(flooded.status === "fit" ? { x50_px: flooded.x50_m as number, x80_px: flooded.x80_m as number } : {}),
  };
}

export interface UnetOutput extends Decoded {
  scores: Float32Array;
  classMap: Uint8Array;
}

export type TensorFactory = (type: string, data: ArrayBufferView, dims: readonly number[]) => TensorLike;

/** One shipped 512 x 512 tile through the exported graph (`image` -> `scores`, softmax inside) and the decoder. */
export async function runUnet(session: SessionLike, tile: Uint8Array, makeTensor: TensorFactory): Promise<UnetOutput> {
  const input = tileToInput(tile, UNET_TILE, UNET_TILE);
  const out = await session.run({ image: makeTensor("float32", input, [1, 3, UNET_TILE, UNET_TILE]) });
  const answer = out.scores;
  const data = answer?.data;
  if (!(data instanceof Float32Array) || data.length !== 3 * UNET_TILE * UNET_TILE)
    throw new RangeError("the graph did not answer `scores` as float32 [1, 3, 512, 512]");
  for (let i = 0; i < data.length; i++)
    if (!Number.isFinite(data[i])) throw new RangeError(`scores[${i}] is not finite`);
  const decoded = decodeInstances(data, UNET_TILE, UNET_TILE);
  return { ...decoded, scores: data, classMap: classMap(data, UNET_TILE, UNET_TILE) };
}
