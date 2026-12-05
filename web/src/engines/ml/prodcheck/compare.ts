// Parity of two runs of a detector graph on one frame (FR-018-58). See t_018_063_detections_compare.test.ts for the rule: detections above `high` are
// matched to the nearest box among the other run's rows above `high - band`, so a swap of two rows of equal score is not a mismatch.

export interface DetectorRows {
  /** n x 4, xyxy in pixels. */
  boxes: ArrayLike<number>;
  labels: ArrayLike<number | bigint>;
  scores: ArrayLike<number>;
}

export interface DetectionComparison {
  ref_detections: number;
  live_detections: number;
  /** Largest L-infinity distance in px between a matched detection and its nearest box in the other run (both directions). */
  max_abs_px: number;
  /** Share of the matches whose nearest box has the same label. */
  label_agreement: number;
  /** Detections whose nearest box in the other run is farther than `radius` (5 px) or that have no candidate: different detections, not a numerical difference. */
  unmatched_ref: number;
  unmatched_live: number;
  /** Largest score difference between a detection and its match. */
  max_abs_score: number;
}

function matchAll(a: DetectorRows, b: DetectorRows, high: number, low: number, radius: number) {
  let maxPx = 0;
  let maxScore = 0;
  let matches = 0;
  let same = 0;
  let unmatched = 0;
  let detections = 0;
  const nb = b.scores.length;
  for (let i = 0; i < a.scores.length; i++) {
    if (!((a.scores[i] as number) >= high)) continue;
    detections++;
    let best = -1;
    let bestD = Number.POSITIVE_INFINITY;
    for (let j = 0; j < nb; j++) {
      if (!((b.scores[j] as number) >= low)) continue;
      let d = 0;
      for (let c = 0; c < 4; c++)
        d = Math.max(d, Math.abs((a.boxes[4 * i + c] as number) - (b.boxes[4 * j + c] as number)));
      if (d < bestD) {
        bestD = d;
        best = j;
      }
    }
    if (best < 0 || bestD > radius) {
      unmatched++;
      continue;
    }
    matches++;
    maxPx = Math.max(maxPx, bestD);
    maxScore = Math.max(maxScore, Math.abs((a.scores[i] as number) - (b.scores[best] as number)));
    if (Number(a.labels[i]) === Number(b.labels[best])) same++;
  }
  return { maxPx, maxScore, matches, same, unmatched, detections };
}

export function compareDetections(
  ref: DetectorRows,
  live: DetectorRows,
  opts: { high?: number; band?: number; radius?: number } = {},
): DetectionComparison {
  const high = opts.high ?? 0.5;
  const low = high - (opts.band ?? 0.1);
  const radius = opts.radius ?? 5;
  const fwd = matchAll(ref, live, high, low, radius);
  const bwd = matchAll(live, ref, high, low, radius);
  const matches = fwd.matches + bwd.matches;
  return {
    ref_detections: fwd.detections,
    live_detections: bwd.detections,
    max_abs_px: Math.max(fwd.maxPx, bwd.maxPx),
    label_agreement: matches === 0 ? 1 : (fwd.same + bwd.same) / matches,
    unmatched_ref: fwd.unmatched,
    unmatched_live: bwd.unmatched,
    max_abs_score: Math.max(fwd.maxScore, bwd.maxScore),
  };
}
