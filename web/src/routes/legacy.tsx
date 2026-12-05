import { LegacyRedirect } from "~/shell/LegacyRedirect";
import type { Route } from "./+types/legacy";

export const meta: Route.MetaFunction = () => [{ title: "PitStudio" }];

// The old addresses (/cases, /studio, /theory, /methods, /results) send the visitor to the App or to Knowledge (FR-018-90).
export default function LegacyRoute() {
  return <LegacyRedirect />;
}
