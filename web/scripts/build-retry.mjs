// The build wrapper's rule for a failed prerender (FR-018-97). React Router prerenders every route through a local preview server, one request at
// a time, with a 10 s timeout and no retry. On a saturated machine a request fails for a transport reason (a refused or reset connection or a
// timeout) and the build dies with `Prerender: Request failed for <path>: ` and an empty message; the same sources build on the next try
// (2026-12-02 and 2026-12-03). A server that answered with an error status, or any other failure, is a real fault and is never retried.

/** True for the output of a prerender request that failed before the server answered. */
export function isTransientPrerenderFailure(output) {
  const text = String(output ?? "");
  if (/Prerender: Request failed for \S+: \d{3}\b/.test(text)) return false;
  if (/Prerender: Request timed out for /.test(text)) return true;
  const failed = /Prerender: Request failed for \S+: ?([^\r\n]*)/.exec(text);
  if (!failed) return false;
  const reason = (failed[1] ?? "").trim();
  return reason === "" || /ECONNREFUSED|ECONNRESET|ETIMEDOUT|EPIPE|socket hang up|aborted/i.test(reason);
}
