import { FolderGit2 } from "lucide-react";
import type { ArchitectureTab, ShellConfig } from "~/shell/config";
import { archTab } from "./architecture";
import { usePublishedProvenance } from "./provenance";

const ARCH_TABS = ["what", "lanes", "studio", "webflow", "science", "contracts", "tools"];

export const shellConfig: ShellConfig = {
  product: "PitStudio",
  repo: "PitStudio",
  author: "Felipe A. Santibanez-Leal",
  ...__BUILD_INFO__,
  repoUrl: "https://github.com/fsantibanezleal/PitStudio",
  routes: [
    // Three entries (FR-018-91): Knowledge holds Reference, Theory, Methods, Results and Studio under its own sub-navigation.
    { path: "/", labelKey: "nav.introduction", end: true },
    { path: "/app", labelKey: "nav.explore" },
    { path: "/knowledge", labelKey: "nav.knowledge" },
  ],
  links: [
    { href: "https://github.com/fsantibanezleal/PitStudio", labelKey: "links.github", icon: FolderGit2 },
  ],
  footer: {
    licenceKey: "footer.licence",
    provenance: [{ labelKey: "footer.provenanceNone" }],
    useProvenance: usePublishedProvenance,
  },
  architectureTabs: ARCH_TABS.map(
    (id): ArchitectureTab => ({ id, titleKey: `arch.${id}.title`, Content: archTab(id) }),
  ),
  access: { digest: __ACCESS_DIGEST__ },
};
