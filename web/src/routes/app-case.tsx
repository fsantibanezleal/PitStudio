import { CasePage } from "~/cases/CasePage";
import type { Route } from "./+types/app-case";

export const meta: Route.MetaFunction = ({ params }) => [{ title: `${params.id ?? "Case"} · PitStudio` }];

export default function AppCaseRoute({ params }: Route.ComponentProps) {
  return <CasePage id={params.id} />;
}
