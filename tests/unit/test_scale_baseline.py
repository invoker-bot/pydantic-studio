from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from benchmarks.scale_baseline import DEFAULT_FIELD_COUNTS, run_baseline

EXPECTED_METRICS = {
    "mutation_ms",
    "web_payload_ms",
    "web_payload_bytes",
    "preview_ms",
    "preview_bytes",
    "snapshot_bytes",
}


def _contains_threshold(value: Any) -> bool:
    if isinstance(value, dict):
        return any(
            "threshold" in str(key).lower() or _contains_threshold(item)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return any(_contains_threshold(item) for item in value)
    return False


def test_scale_baseline_defaults_and_metrics() -> None:
    assert DEFAULT_FIELD_COUNTS == (100, 1_000, 5_000)

    payload = run_baseline((3,), repeats=1)

    assert payload["repeats"] == 1
    assert len(payload["results"]) == 1
    result = payload["results"][0]
    assert result["field_count"] == 3
    assert set(result["metrics"]) == EXPECTED_METRICS
    assert result["metrics"]["mutation_ms"] >= 0
    assert result["metrics"]["web_payload_ms"] >= 0
    assert result["metrics"]["web_payload_bytes"] > 0
    assert result["metrics"]["preview_ms"] >= 0
    assert result["metrics"]["preview_bytes"] > 0
    assert result["metrics"]["snapshot_bytes"] > 0


def test_committed_scale_baseline_has_exact_default_sizes_and_no_threshold() -> None:
    baseline_path = Path(__file__).parents[2] / "benchmarks" / "scale-baseline.json"
    payload = json.loads(baseline_path.read_text(encoding="utf-8"))

    assert [result["field_count"] for result in payload["results"]] == list(
        DEFAULT_FIELD_COUNTS
    )
    assert all(set(result["metrics"]) == EXPECTED_METRICS for result in payload["results"])
    assert not _contains_threshold(payload)
