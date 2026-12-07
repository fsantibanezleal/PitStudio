import type { ArtefactRecord } from "~/cases/types";
import { ClockControls } from "./ClockControls";
import type { SimClock } from "./clock";
import { timeDrivenOf } from "./timeDriven";

/** The page's clock controls, drawn only where something on the page is time-driven (FR-018-95). */
export function ClockSlot({
  artefacts,
  caseId,
  clock,
  videos,
}: {
  artefacts: readonly ArtefactRecord[];
  caseId: string;
  clock: SimClock;
  videos: readonly unknown[];
}) {
  return timeDrivenOf(artefacts, caseId, videos).any ? <ClockControls clock={clock} /> : null;
}
