# Historical cases

Each of the six groups contains 19 candidate schematics. The SHA-256 and source row for every case are in [manifest.json](manifest.json). Candidate files are kept byte-for-byte as evaluated. The generation candidate `gpt-6.2-sol/090` includes its original `matrix.kicad_sch` child sheet, recovered from the matching historical project. The group names identify historical batches.

| Track | Candidate groups |
| --- | --- |
| Generation | `glm-5.4`, `gpt-6.2-sol`, `kimi-k3.1-pro` |
| Reconstruction | `ds-4.1-1126`, `gpt-6-sol-1124`, `kimi-3.1-1124` |

[`generation-inputs/`](generation-inputs/) contains the 19 original task folders used for netlist-to-schematic generation. The per-case `generation_inputs_sha256` entries in the manifest pin all task files. The [main README](../README.md#generate-a-candidate-from-the-bundled-netlist) describes the format and prompt-only generation procedure.

The reference schematics and source PNGs come from **Open Schematics** by bshada, which publishes its collection under CC BY 4.0 and requests compliance with the original projects' licenses. Each case record links to its original project. The software license covers the evaluator and original demo. Rights in the upstream hardware designs remain with their respective owners.

- [Open Schematics dataset card and citation](https://huggingface.co/datasets/bshada/open-schematics)
- [Creative Commons Attribution 4.0 International](https://creativecommons.org/licenses/by/4.0/)

Run `sch-bench prepare-data --out data/historical` to fetch the dataset inputs. This writes fresh KiCad 10.0.7 reference copies. The manifest records four case-specific preparation steps from the archived examples. Case `009` preserves the original multi-unit assignments. Case `016` removes one upstream wire that is absent from the archive and restores the archived pin numbering for two symbols. Case `019` restores five archived reference designators. Case `070` keeps the single-sheet root used in the benchmark by omitting three child-sheet boxes. These steps run during data preparation. The evaluators preserve their inputs.

Upstream PNGs and prepared CAD can differ byte-for-byte from the original benchmark archive. `data/historical/provenance.json` records the hashes actually used. `--local-references PATH` uses a folder of archived schematics and PNGs, verifies their historical hashes, and copies them unchanged. For a single case, add `--case 012`. Use `--generation-inputs` to create task folders under `data/historical/generation/cases/`.
