// The pixels of a raster map (FR-020-56). One RGBA pixel per cell, so that the canvas can scale the image to a whole device-pixel rectangle without
// smoothing: every pixel of the plot then belongs to one cell and no antialiased cell edge blends two colours into a lattice.
import { type ColormapName, colormap } from "./colormaps";

/** RGBA bytes of nx by ny cells in row order (row 0 on top). A null or non-finite value is a transparent gap; others saturate at the ends of the scale. */
export function rasterRgba(
  values: ReadonlyArray<number | null | undefined>,
  nx: number,
  ny: number,
  colour: { colormap: ColormapName; vmin: number; vmax: number },
): Uint8ClampedArray<ArrayBuffer> {
  if (values.length !== nx * ny)
    throw new RangeError(`a raster of ${nx} x ${ny} cells needs ${nx * ny} values, got ${values.length}`);
  const out = new Uint8ClampedArray(new ArrayBuffer(nx * ny * 4));
  const span = colour.vmax - colour.vmin;
  for (let k = 0; k < values.length; k++) {
    const v = values[k];
    if (v === null || v === undefined || !Number.isFinite(v)) continue;
    const [r, g, b] = colormap(colour.colormap, (v - colour.vmin) / span);
    out[k * 4] = r;
    out[k * 4 + 1] = g;
    out[k * 4 + 2] = b;
    out[k * 4 + 3] = 255;
  }
  return out;
}

/** A css-pixel rectangle as whole device pixels: the edges are rounded, the size is the difference of the rounded edges. */
export function deviceRect(
  r: { x: number; y: number; w: number; h: number },
  dpr: number,
): { x: number; y: number; w: number; h: number } {
  const x = Math.round(r.x * dpr);
  const y = Math.round(r.y * dpr);
  return { x, y, w: Math.round((r.x + r.w) * dpr) - x, h: Math.round((r.y + r.h) * dpr) - y };
}

/** n evenly spaced values from vmin to vmax, ends included (one value when the range is a point). */
export function colourTicks(vmin: number, vmax: number, n: number): number[] {
  if (!(vmax > vmin) || n < 2) return [vmin];
  return Array.from({ length: n }, (_, i) => vmin + ((vmax - vmin) * i) / (n - 1));
}
