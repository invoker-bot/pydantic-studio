# Full-tree scale baseline

This directory records the current cost of the existing full-tree protocol at
100, 1,000, and 5,000 defaulted integer fields. The script measures one
successful mutation, the complete Web payload and compact JSON size, YAML
preview rendering and size, and the total bytes retained by the snapshot ring.

Run it manually from the repository root:

```bash
uv run python benchmarks/scale_baseline.py \
  --fields 100 1000 5000 --repeats 3 \
  --output benchmarks/scale-baseline.json
```

This is a non-gating diagnostic record. It intentionally has no pass/fail
threshold and is not run by CI. The measurements document the current behavior;
they do not by themselves trigger or justify a Web protocol rewrite.
