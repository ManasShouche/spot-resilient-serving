"""The results explorer (docs/viz/) must match results/ and the Python cost model."""

import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from kvevac.costmodel import recompute_s
from kvevac.planner_trials import KV_BYTES_PER_TOKEN, L40S_MEASURED, RESTORE_BPS

ROOT = Path(__file__).resolve().parents[1]
VIZ = ROOT / "docs" / "viz"


def _build_module():
    spec = importlib.util.spec_from_file_location("build_viz", ROOT / "scripts" / "build_viz.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_data_js_is_current():
    assert (VIZ / "data.js").read_text() == _build_module().build(), (
        "docs/viz/data.js is stale; run python scripts/build_viz.py")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
def test_js_cost_model_matches_python():
    params = {"setup_s": 0.2, "prefill_tokens_per_s": L40S_MEASURED.prefill_tokens_per_s,
              "attention_knee_tokens": L40S_MEASURED.attention_knee_tokens,
              "kv_bytes_per_token": KV_BYTES_PER_TOKEN, "restore_Bps": RESTORE_BPS}
    tokens = [0, 1, 4_096, 22_000, 54_000, 120_000]
    script = (f"const m = require({json.dumps(str(VIZ / 'costmodel.js'))});"
              f"const p = {json.dumps(params)};"
              f"console.log(JSON.stringify({{rec: {tokens}.map(t => m.recomputeS(t, p)),"
              f" res: {tokens}.map(t => m.restoreS(t, p)), cross: m.crossoverTokens(p)}}));")
    out = json.loads(subprocess.run(["node", "-e", script], check=True, capture_output=True,
                                    text=True).stdout)
    for t, rec, res in zip(tokens, out["rec"], out["res"], strict=True):
        assert rec == pytest.approx(recompute_s(t, L40S_MEASURED), rel=1e-12)
        assert res == pytest.approx(t * KV_BYTES_PER_TOKEN / RESTORE_BPS, rel=1e-12)
    cross = out["cross"]
    assert cross * KV_BYTES_PER_TOKEN / RESTORE_BPS < recompute_s(cross, L40S_MEASURED)
    assert ((cross - 1) * KV_BYTES_PER_TOKEN / RESTORE_BPS
            >= recompute_s(cross - 1, L40S_MEASURED))
