// Restore-vs-recompute cost model, ported from kvevac/costmodel.py (recompute_s,
// crossover_tokens) and kvevac/planner_trials.py (session_value_s, where a restore is
// bytes / read-back rate with no fixed setup). tests/test_viz.py checks it against Python.
(function (root) {
  "use strict";

  function recomputeS(tokens, p) {
    if (tokens <= 0) return 0;
    const perToken = (1 + tokens / (2 * p.attention_knee_tokens)) / p.prefill_tokens_per_s;
    return p.setup_s + tokens * perToken;
  }

  function restoreS(tokens, p) {
    if (tokens <= 0) return 0;
    return (tokens * p.kv_bytes_per_token) / p.restore_Bps;
  }

  // Smallest context at which restore beats recompute, or null if it never does below
  // maxTokens. Recompute is convex and restore linear, so binary search is exact.
  function crossoverTokens(p, maxTokens) {
    maxTokens = maxTokens || 1000000;
    const wins = (t) => restoreS(t, p) < recomputeS(t, p);
    if (!wins(maxTokens)) return null;
    let lo = 1, hi = maxTokens;
    while (lo < hi) {
      const mid = Math.floor((lo + hi) / 2);
      if (wins(mid)) hi = mid; else lo = mid + 1;
    }
    return lo;
  }

  const api = { recomputeS, restoreS, crossoverTokens };
  if (typeof module !== "undefined" && module.exports) module.exports = api;
  else root.CostModel = api;
})(this);
