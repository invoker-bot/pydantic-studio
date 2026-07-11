"""Record the current full-tree costs at representative schema sizes."""

from __future__ import annotations

import argparse
import json
import platform
from pathlib import Path
from statistics import median
from time import perf_counter_ns
from typing import TYPE_CHECKING

from pydantic import create_model

from pydantic_studio import __version__
from pydantic_studio.renderers.html.render import render_yaml_preview
from pydantic_studio.renderers.html.serialize import tree_to_json
from pydantic_studio.tree.builder import build_form_tree

if TYPE_CHECKING:
    from collections.abc import Iterable, Sequence
    from typing import Any

DEFAULT_FIELD_COUNTS = (100, 1_000, 5_000)
DEFAULT_REPEATS = 3


def _elapsed_ms(start_ns: int) -> float:
    return (perf_counter_ns() - start_ns) / 1_000_000


def _compact_json_bytes(payload: object) -> bytes:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def _measure_once(field_count: int) -> dict[str, float | int]:
    fields: dict[str, Any] = {
        f"field_{index}": (int, 0) for index in range(field_count)
    }
    schema = create_model(f"ScaleModel{field_count}", **fields)
    tree = build_form_tree(schema)

    started = perf_counter_ns()
    mutation = tree.set_value("field_0", 1)
    mutation_ms = _elapsed_ms(started)
    if not mutation.ok:
        msg = f"scale baseline mutation failed: {mutation.errors}"
        raise RuntimeError(msg)

    started = perf_counter_ns()
    wire_payload = tree_to_json(tree)
    wire_bytes = _compact_json_bytes(wire_payload)
    web_payload_ms = _elapsed_ms(started)

    started = perf_counter_ns()
    preview = render_yaml_preview(tree)
    preview_bytes = preview.encode("utf-8")
    preview_ms = _elapsed_ms(started)

    return {
        "mutation_ms": mutation_ms,
        "web_payload_ms": web_payload_ms,
        "web_payload_bytes": len(wire_bytes),
        "preview_ms": preview_ms,
        "preview_bytes": len(preview_bytes),
        "snapshot_bytes": sum(len(snapshot) for snapshot in tree.snapshots),
    }


def _median_metrics(samples: Sequence[dict[str, float | int]]) -> dict[str, float | int]:
    metrics: dict[str, float | int] = {}
    for name in samples[0]:
        value = median(sample[name] for sample in samples)
        metrics[name] = int(value) if name.endswith("_bytes") else round(float(value), 3)
    return metrics


def run_baseline(field_counts: Iterable[int], *, repeats: int) -> dict[str, Any]:
    """Measure each requested field count and return a JSON-ready payload."""
    counts = tuple(field_counts)
    if not counts or any(count < 1 for count in counts):
        raise ValueError("field counts must be positive")
    if repeats < 1:
        raise ValueError("repeats must be positive")

    results = []
    for field_count in counts:
        samples = [_measure_once(field_count) for _ in range(repeats)]
        results.append(
            {
                "field_count": field_count,
                "metrics": _median_metrics(samples),
            }
        )
    return {
        "python_version": platform.python_version(),
        "package_version": __version__,
        "repeats": repeats,
        "results": results,
    }


def _parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--fields",
        type=int,
        nargs="+",
        default=DEFAULT_FIELD_COUNTS,
        help="field counts to measure",
    )
    parser.add_argument("--repeats", type=int, default=DEFAULT_REPEATS)
    parser.add_argument(
        "--output",
        type=Path,
        default=Path(__file__).with_name("scale-baseline.json"),
    )
    return parser.parse_args(argv)


def main(argv: Sequence[str] | None = None) -> int:
    """Run the manual baseline and write its JSON record."""
    args = _parse_args(argv)
    payload = run_baseline(args.fields, repeats=args.repeats)
    args.output.write_text(f"{json.dumps(payload, indent=2)}\n", encoding="utf-8")
    print(json.dumps(payload, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
