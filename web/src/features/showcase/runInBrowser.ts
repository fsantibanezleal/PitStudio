// The slot of the frame viewer (FR-018-103): an in-browser engine registers a function for a case, and the viewer of that case offers "Run in your
// browser" for the frame it shows. The function gets the frame (its id, file name and url, the shape of an image of the published run's list) and
// returns what it computed: the boxes themselves, or a run with COCO `results` (and an `agreement` with the recorded boxes, and a `foreground` mask for a
// segmentation model). It may throw, and the viewer says so.
import type { OverlayBox, OverlayImage } from "./cocoOverlay";

/** The frame handed to the engine: an image of the published list, with the file name in both spellings. */
export type EngineFrame = OverlayImage & { file_name: string };

export interface LiveRun {
  results?: Array<{ image_id: number; category_id: number; bbox: number[]; score: number }>;
  agreement?: { agreement: number; matched?: number; recorded?: number; live?: number };
  /** 1 where a pixel is foreground, `width` x `height`, row major */
  foreground?: Uint8Array;
  width?: number;
  height?: number;
}

export type RunInBrowser = (image: EngineFrame) => Promise<OverlayBox[] | LiveRun> | OverlayBox[] | LiveRun;

const slots = new Map<string, RunInBrowser>();

/** Fills the slot of a case; `null` empties it. */
export function registerRunInBrowser(caseId: string, fn: RunInBrowser | null): void {
  if (fn) slots.set(caseId, fn);
  else slots.delete(caseId);
}

export function runInBrowserFor(caseId: string): RunInBrowser | null {
  return slots.get(caseId) ?? null;
}
