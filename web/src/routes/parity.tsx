import { useEffect, useState } from "react";
import { installParityRunner } from "~/engines/parity/runner";
import type { Route } from "./+types/parity";

export const meta: Route.MetaFunction = () => [{ title: "Parity runner · PitStudio" }];

const TITLE = "Parity runner";
const READY = "ready";
const LOADING = "loading";

// Unlisted page driven by the browser parity tests (web/e2e/parity): it installs `window.__pitstudio.parity` and shows nothing else.
export default function ParityRunnerPage() {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    installParityRunner(window as unknown as { __pitstudio?: Record<string, unknown> });
    setReady(true);
  }, []);
  return (
    <main>
      <h1>{TITLE}</h1>
      <p data-testid="parity-status">{ready ? READY : LOADING}</p>
    </main>
  );
}
