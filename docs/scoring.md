# Scoring policies

## Generation

The generation evaluator compares KiCad-exported component inventories and pin endpoint groups, including single-endpoint nets. Network names and export order are ignored. It also measures wire intersections with symbol bodies, area overlap between symbol bodies, and symbols extending beyond the physical sheet. Each check can pass, fail, or remain unresolved. Any confirmed violation fails the task. All four checks must pass for the task to pass.

The [readability rubric](../src/schematic_bench/resources/rubric.md) covers ten criteria. Fix applicability before any candidate is reviewed. Each applicable criterion contributes equally to the mean of the reviewer scores. The percentage equals `100 × sum of scores / (3 × applicable criteria)`. A complete review with at least one applicable criterion is required to publish a percentage. The overall task status comes from the four measured checks.

## Reconstruction

The `image-observable-single-sheet-v7` policy scores the visual and electrical content visible in a single-sheet drawing. Each input must declare a KiCad 10.0-series generator version or have admissible evidence under the input version policy. The exporter must be KiCad CLI 10.0.7. The evaluator uses unmodified input snapshots and reports input hashes, environment details and check-level evidence.

| Diagnostic score component | Points |
| --- | ---: |
| Native symbols, visible identifiers, values and local shape | 25 |
| Electrical terminal positions | 15 |
| Connectivity | 35 |
| Electrical paths | 10 |
| Annotation text | 5 |
| Electrical-only foreground render | 10 |

The default grading configuration permits a global uniform scale and translation and uses a 2.54 mm local electrical tolerance. The electrical-only foreground F1 must be at least 0.9. Local component shapes use a 0.254 mm tolerance. Three components of the diagnostic score (native symbols, terminal positions and paths) map continuous quality `q` through `(exp(-5 * sqrt(1 - q)) - exp(-5)) / (1 - exp(-5))`. Connectivity multiplies pin-pair F1 by endpoint inventory F1. Extra and duplicate components or pins remain distinct occurrences and reduce credit. Annotation text is scored by character F1. Passing the task requires the mandatory checks, so a high diagnostic value can coexist with a failed task.

See [the frozen defaults](evaluation-defaults.json) and the evaluator reports for the full per-case results. A source image supplied for reconstruction provides reference context in the report. Rendering and diagnostic scoring operate on the two CAD inputs.
