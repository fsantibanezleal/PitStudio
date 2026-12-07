// Browser decoding of a shipped frame or photo to RGB bytes: no colour conversion and no alpha premultiplication, so the bytes are the file's pixels, the
// pixels the Python reference (ONNX Runtime CPU) read from the same file. The shipped files are lossless (PNG or lossless WebP).
import type { DecodedImage } from "./adapters";

export async function loadRgbFromUrl(
  url: string,
  fetchImpl: typeof fetch = globalThis.fetch.bind(globalThis),
): Promise<DecodedImage> {
  const response = await fetchImpl(url);
  if (!response.ok) throw new Error(`the image request answered ${response.status}`);
  const blob = await response.blob();
  const bitmap = await createImageBitmap(blob, { colorSpaceConversion: "none", premultiplyAlpha: "none" });
  try {
    const { width, height } = bitmap;
    const canvas = new OffscreenCanvas(width, height);
    const ctx = canvas.getContext("2d", { willReadFrequently: true, colorSpace: "srgb" });
    if (!ctx) throw new Error("no 2D canvas context");
    ctx.drawImage(bitmap, 0, 0);
    const rgba = ctx.getImageData(0, 0, width, height).data;
    const rgb = new Uint8Array(width * height * 3);
    for (let i = 0, j = 0; i < rgba.length; i += 4, j += 3) {
      rgb[j] = rgba[i] as number;
      rgb[j + 1] = rgba[i + 1] as number;
      rgb[j + 2] = rgba[i + 2] as number;
    }
    return { rgb, width, height };
  } finally {
    bitmap.close();
  }
}
