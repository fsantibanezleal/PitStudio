// One frame through the exported detector graph (FR-018-58, spec 009 FR-009-35): the shipped 640 x 640 frame becomes `images`, `orig_target_sizes` is the
// int64 [[640, 640]], and the graph answers labels, boxes (xyxy, px) and scores for its 300 selected queries. The post-processor and the top-300
// selection are inside the graph: there is no non-maximum suppression here.
import { type DetectorOutput, frameToTensor, ORIG_TARGET_SIZES } from "./detector";
import type { SessionLike, TensorLike } from "./ort";

export const DETECTOR_SIZE = 640;
export const DETECTOR_QUERIES = 300;

export type TensorFactory = (type: string, data: ArrayBufferView, dims: readonly number[]) => TensorLike;

/** The graph answer of one frame, checked against the signature of FR-009-35. */
export async function runDetector(
  session: SessionLike,
  frame: Uint8Array,
  makeTensor: TensorFactory,
): Promise<DetectorOutput & { labels: BigInt64Array }> {
  if (frame.length !== DETECTOR_SIZE * DETECTOR_SIZE * 3)
    throw new RangeError(
      `the frame holds ${frame.length} bytes, ${DETECTOR_SIZE} x ${DETECTOR_SIZE} x 3 = ${DETECTOR_SIZE * DETECTOR_SIZE * 3} expected`,
    );
  const images = makeTensor("float32", frameToTensor(frame, DETECTOR_SIZE, DETECTOR_SIZE), [
    1,
    3,
    DETECTOR_SIZE,
    DETECTOR_SIZE,
  ]);
  const sizes = makeTensor("int64", ORIG_TARGET_SIZES.slice(), [1, 2]);
  const out = await session.run({ images, orig_target_sizes: sizes });
  const labels = out.labels?.data;
  const boxes = out.boxes?.data;
  const scores = out.scores?.data;
  if (!(labels instanceof BigInt64Array) || labels.length !== DETECTOR_QUERIES)
    throw new RangeError("the graph did not answer `labels` as int64 [1, 300]");
  if (!(boxes instanceof Float32Array) || boxes.length !== 4 * DETECTOR_QUERIES)
    throw new RangeError("the graph did not answer `boxes` as float32 [1, 300, 4]");
  if (!(scores instanceof Float32Array) || scores.length !== DETECTOR_QUERIES)
    throw new RangeError("the graph did not answer `scores` as float32 [1, 300]");
  for (let i = 0; i < boxes.length; i++)
    if (!Number.isFinite(boxes[i])) throw new RangeError(`boxes[${i}] is not finite`);
  for (let i = 0; i < scores.length; i++)
    if (!Number.isFinite(scores[i])) throw new RangeError(`scores[${i}] is not finite`);
  return { labels, boxes, scores };
}
