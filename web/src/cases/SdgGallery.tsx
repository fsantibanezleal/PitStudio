import { useTranslation } from "react-i18next";
import styles from "./cases.module.css";
import type { GalleryModel } from "./galleryIndex";
import { LazyImg } from "./LazyImg";
import type { ArtefactRecord } from "./types";

/** The producer's header strip above the tiles of a sheet (`header_px` of the gallery builder), in pixels. */
const HEADER_PX = 22;

/**
 * The image gallery of a published run (FR-018-92): one figure per sheet of annotated thumbnails that a published artefact backs,
 * grouped by arm, each sheet requested only when it nears the viewport, with the producer label and the honesty label in place.
 */
export function SdgGallery({
  gallery,
  artefacts,
}: {
  gallery: GalleryModel | null;
  artefacts: readonly ArtefactRecord[];
}) {
  const { t } = useTranslation("cases");
  if (!gallery) return null;
  const base = import.meta.env.BASE_URL;
  const shown = gallery.sheets.flatMap((sheet) => {
    const backing = artefacts.find((a) => a.kind === "image" && a.path.endsWith(`/${sheet.file}`));
    return backing ? [{ sheet, src: `${base}${backing.path}` }] : [];
  });
  const rows = (tiles: number) => Math.max(1, Math.ceil(tiles / gallery.columns));
  return (
    <section data-testid="sdg-gallery" className={styles.gallery} aria-labelledby="sdg-gallery-title">
      <h4 id="sdg-gallery-title">{t("gallery.title", { count: gallery.thumbnailCount })}</h4>
      <p className={styles.producer} data-producer="gallery">
        {t("gallery.producer", { producer: gallery.producer, interpolation: { escapeValue: false } })}
      </p>
      <p className={styles.unit}>{t("gallery.honesty")}</p>
      {gallery.classesWithoutInstance.length > 0 && (
        <p className={styles.unit}>
          {t("gallery.noInstance", { classes: gallery.classesWithoutInstance.join(", ") })}
        </p>
      )}
      {gallery.arms.map((arm) => (
        <div key={arm}>
          <h5>{t("gallery.arm", { arm })}</h5>
          {shown
            .filter((s) => s.sheet.arm === arm)
            .map(({ sheet, src }) => (
              <figure key={sheet.file} data-sheet={sheet.file} className={styles.sheet}>
                <LazyImg
                  src={src}
                  width={gallery.columns * gallery.tile.width}
                  height={HEADER_PX + rows(sheet.tiles) * gallery.tile.height}
                  alt={t("gallery.alt", { count: sheet.tiles, class: sheet.className, arm: sheet.arm })}
                  className={styles.sheetImg}
                />
                <figcaption className={styles.unit}>
                  {t("gallery.caption", { class: sheet.className, count: sheet.tiles })}
                </figcaption>
              </figure>
            ))}
        </div>
      ))}
    </section>
  );
}
