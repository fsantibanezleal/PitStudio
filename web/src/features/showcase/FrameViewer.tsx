import { useEffect, useId, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Attribution } from "~/cases/BuiltWithView";
import styles from "~/cases/cases.module.css";
import { boxLabel, categoryColour, type OverlayBox, type OverlayRun } from "./cocoOverlay";
import type { LiveRun, RunInBrowser } from "./runInBrowser";

const DEFAULT_THRESHOLD = 0.25;

/** The foreground mask a segmentation engine computed live: a translucent layer over the frame, one pixel of the mask per cell of its width and height. */
function LiveMask({ run }: { run: LiveRun }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current;
    const ctx = canvas?.getContext("2d");
    const { foreground, width, height } = run;
    if (!canvas || !ctx || !foreground || !width || !height || foreground.length !== width * height) return;
    const img = ctx.createImageData(width, height);
    for (let i = 0; i < foreground.length; i++) {
      if (foreground[i] === 0) continue;
      img.data.set([0, 114, 178, 100], i * 4);
    }
    ctx.putImageData(img, 0, 0);
  }, [run]);
  if (!run.foreground || !run.width || !run.height) return null;
  return (
    <canvas
      ref={ref}
      width={run.width}
      height={run.height}
      data-kind="live-mask"
      aria-hidden="true"
      style={{
        position: "absolute",
        inset: 0,
        width: "100%",
        height: "100%",
        pointerEvents: "none",
        imageRendering: "pixelated",
      }}
    />
  );
}

/** One box: an outline in the class colour with the class and score above it, and the mask polygons beneath. */
function Boxes({
  boxes,
  kind,
  masks,
  dash,
}: {
  boxes: readonly OverlayBox[];
  kind: "prediction" | "truth" | "live";
  masks: boolean;
  dash?: string;
}) {
  return (
    <>
      {masks &&
        boxes.flatMap((b, i) =>
          (b.polygons ?? []).map((p, k) => (
            <polygon
              // biome-ignore lint/suspicious/noArrayIndexKey: the boxes of a frame have no id of their own, their order is their identity
              key={`m${kind}${i}-${k}`}
              data-kind="mask"
              data-source={kind}
              points={p.reduce((s, c, n) => (n % 2 === 0 ? `${s} ${c}` : `${s},${c}`), "").trim()}
              fill={categoryColour(b.categoryId)}
              fillOpacity={0.35}
              stroke="none"
            />
          )),
        )}
      {boxes.map((b, i) => {
        const [x, y, w, h] = b.bbox;
        const colour = kind === "truth" ? "#ffffff" : categoryColour(b.categoryId);
        return (
          // biome-ignore lint/suspicious/noArrayIndexKey: the boxes of a frame have no id of their own, their order is their identity
          <g key={`${kind}${i}`}>
            <rect
              data-kind={kind}
              x={x}
              y={y}
              width={w}
              height={h}
              fill="none"
              stroke={colour}
              strokeWidth={kind === "truth" ? 2 : 3}
              strokeDasharray={dash}
            />
            <text
              data-kind="label"
              x={x + 2}
              y={Math.max(y - 4, 12)}
              fill={colour}
              stroke="#000000"
              strokeWidth={0.6}
              paintOrder="stroke"
              fontSize={14}
            >
              {boxLabel(b)}
            </text>
          </g>
        );
      })}
    </>
  );
}

/**
 * The frame viewer (FR-018-103): the frames of a published run with a trained model's recorded predictions drawn over them. The visitor browses the
 * frames, sets the score threshold, shows the masks and the ground truth (a dashed outline: a second style). With `onRunInBrowser` the visitor can
 * rerun the shown frame in the browser; those boxes are dotted, and a failing engine says so in one line without touching the recorded boxes.
 */
export function FrameViewer({
  run,
  producer,
  onRunInBrowser,
  title,
}: {
  run: OverlayRun;
  /** The readable attribution line of this visual (the tool, the model, the NVIDIA mark). */
  producer?: string;
  onRunInBrowser?: RunInBrowser;
  title?: string;
}) {
  const { t } = useTranslation("cases");
  const uid = useId();
  const [at, setAt] = useState(0);
  const [threshold, setThreshold] = useState(DEFAULT_THRESHOLD);
  const [masks, setMasks] = useState(true);
  const [truth, setTruth] = useState(false);
  const [live, setLive] = useState<Record<number, OverlayBox[]>>({});
  const [liveRun, setLiveRun] = useState<Record<number, LiveRun>>({});
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const image = run.images[at] ?? run.images[0];
  const predictions = useMemo(
    () => (image ? (run.predictions.get(image.id) ?? []).filter((b) => (b.score ?? 0) >= threshold) : []),
    [run, image, threshold],
  );
  if (!image) return null;
  const liveBoxes = (live[image.id] ?? []).filter((b) => (b.score ?? 0) >= threshold);

  const rerun = async () => {
    if (!onRunInBrowser) return;
    setBusy(true);
    setFailure(null);
    try {
      const out = await onRunInBrowser({ ...image, file_name: image.fileName });
      const names = new Map(run.categories.map((c) => [c.id, c.name]));
      const boxes = Array.isArray(out)
        ? out
        : (out.results ?? []).flatMap((r): OverlayBox[] =>
            names.has(r.category_id) && r.bbox.length === 4
              ? [
                  {
                    categoryId: r.category_id,
                    category: names.get(r.category_id) as string,
                    bbox: r.bbox as OverlayBox["bbox"],
                    score: r.score,
                  },
                ]
              : [],
          );
      setLive((l) => ({ ...l, [image.id]: boxes }));
      if (!Array.isArray(out)) setLiveRun((l) => ({ ...l, [image.id]: out }));
    } catch (e) {
      setFailure(e instanceof Error ? e.message : t("overlay.failed"));
    } finally {
      setBusy(false);
    }
  };

  return (
    <figure className={styles.panel} data-visual="detection" data-testid="frame-viewer">
      {title && <h3>{title}</h3>}
      <div style={{ position: "relative", maxWidth: image.width }}>
        <img
          src={image.url}
          width={image.width}
          height={image.height}
          alt={t("overlay.frame", { n: at + 1, count: run.images.length })}
          style={{ display: "block", width: "100%", height: "auto" }}
          loading="lazy"
        />
        <svg
          viewBox={`0 0 ${image.width} ${image.height}`}
          role="img"
          aria-label={t("overlay.drawn", { count: predictions.length, n: at + 1 })}
          style={{ position: "absolute", inset: 0, width: "100%", height: "100%" }}
        >
          {truth && <Boxes boxes={run.truth.get(image.id) ?? []} kind="truth" masks={false} dash="6 4" />}
          <Boxes boxes={predictions} kind="prediction" masks={masks} />
          <Boxes boxes={liveBoxes} kind="live" masks={masks} dash="2 3" />
        </svg>
        {masks && liveRun[image.id] && <LiveMask run={liveRun[image.id] as LiveRun} />}
      </div>
      <div className={styles.chips}>
        <button type="button" onClick={() => setAt((a) => (a + run.images.length - 1) % run.images.length)}>
          {t("overlay.previous")}
        </button>
        <span className={styles.unit}>{t("overlay.frame", { n: at + 1, count: run.images.length })}</span>
        <button type="button" onClick={() => setAt((a) => (a + 1) % run.images.length)}>
          {t("overlay.next")}
        </button>
        <label>
          <input type="checkbox" checked={masks} onChange={(e) => setMasks(e.target.checked)} />{" "}
          {t("overlay.masks")}
        </label>
        <label>
          <input type="checkbox" checked={truth} onChange={(e) => setTruth(e.target.checked)} />{" "}
          {t("overlay.truth")}
        </label>
        <label htmlFor={`${uid}-score`}>{t("overlay.score", { value: threshold.toFixed(2) })}</label>
        <input
          id={`${uid}-score`}
          type="range"
          min={0}
          max={1}
          step={0.01}
          value={threshold}
          aria-label={t("overlay.scoreLabel")}
          onChange={(e) => setThreshold(Number(e.target.value))}
        />
        {onRunInBrowser && (
          <button type="button" disabled={busy} onClick={rerun}>
            {busy ? t("overlay.running") : t("overlay.run")}
          </button>
        )}
      </div>
      <p className={styles.unit}>
        {t("overlay.counts", {
          predictions: predictions.length,
          truth: (run.truth.get(image.id) ?? []).length,
        })}
      </p>
      {liveRun[image.id]?.agreement && (
        <p className={styles.unit} data-testid="live-agreement">
          {t("overlay.agreement", {
            percent: Math.round((liveRun[image.id]?.agreement?.agreement ?? 0) * 100),
          })}
        </p>
      )}
      {failure && (
        <p role="alert" className={styles.failed}>
          {t("overlay.engineFailed", { detail: failure })}
        </p>
      )}
      {producer ? (
        <p className={styles.producer} data-producer="detection">
          {producer}
        </p>
      ) : (
        <Attribution kind="detection" />
      )}
    </figure>
  );
}
