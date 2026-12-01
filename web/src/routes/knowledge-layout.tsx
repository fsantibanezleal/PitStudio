import { Outlet } from "react-router";
import { KnowledgeNav } from "~/shell/KnowledgeNav";

// Knowledge holds the reference, the theory, the methods, the results and the studio, with one sub-navigation (FR-018-91).
export default function KnowledgeLayout() {
  return (
    <>
      <KnowledgeNav />
      <Outlet />
    </>
  );
}
