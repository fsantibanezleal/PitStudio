import { CaseKnowledge } from "~/knowledge/CaseKnowledge";
import type { Route } from "./+types/knowledge-case";

export const meta: Route.MetaFunction = ({ params }) => [
  { title: `How ${params.id ?? "a case"} was computed · PitStudio` },
];

/** `/knowledge/cases/<id>/`: how a case's results were computed (FR-018-102). */
export default function KnowledgeCaseRoute({ params }: Route.ComponentProps) {
  return <CaseKnowledge id={params.id} />;
}
